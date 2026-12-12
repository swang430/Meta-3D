"""PDF Generation Service for Reports

This module generates PDF reports using ReportLab.
Integrates with ChartGenerator and TemplateRenderer for complete report generation.
Supports advanced chart types including time series with anomalies, box plots,
radar charts, and comparison bar charts.
"""
import os
import logging
import math
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Any, Optional
from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4, LETTER, landscape, portrait
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    PageBreak, Image, KeepTogether, ListFlowable, ListItem
)
from reportlab.pdfgen import canvas

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from pathlib import Path

from app.services.road_test.run_settings import network_overrides
from app.services.chart_generator import ChartGenerator
from app.services.template_renderer import TemplateRenderer

# 证书保持既有字体；报告使用随应用打包的 OFL 字体，不依赖阅读器替代字体。
CJK_FONT = 'STSong-Light'
pdfmetrics.registerFont(UnicodeCIDFont(CJK_FONT))
REPORT_FONT = 'NotoSansSC-Regular'
REPORT_BOLD_FONT = 'NotoSansSC-Bold'
_FONT_DIR = Path(__file__).resolve().parents[1] / 'assets' / 'fonts'
for _name in (REPORT_FONT, REPORT_BOLD_FONT):
    pdfmetrics.registerFont(TTFont(_name, str(_FONT_DIR / f'{_name}.ttf')))
pdfmetrics.registerFontFamily(REPORT_FONT, normal=REPORT_FONT, bold=REPORT_BOLD_FONT,
                            italic=REPORT_FONT, boldItalic=REPORT_BOLD_FONT)

logger = logging.getLogger(__name__)


def _vrt_number(value, *, coordinate=False, missing="未知"):
    """只用于报告显示，不改归档数值、时间戳和摘要。"""
    if type(value) not in (int, float) or not math.isfinite(value):
        return missing
    if abs(value) >= 1e21:
        return str(value)
    digits = 6 if coordinate else 3
    # 与界面 toFixed 一样，对二进制数恰好在中点的情况向远离零的方向舍入。
    rounded = Decimal(value or 0).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    if value and not rounded:
        return (">-" if value < 0 else "<") + ("0.000001" if coordinate else "0.001")
    text = str(rounded)
    return text if coordinate else text.rstrip("0").rstrip(".")


def _vrt_coordinates(position):
    coordinates = [_vrt_number(position.get(key), coordinate=True) for key in ("lat", "lon")]
    return "未知" if "未知" in coordinates else f"({coordinates[0]}, {coordinates[1]})"


def _vrt_endpoint(route, key, index):
    label = route.get(key)
    if isinstance(label, str) and label.strip():
        return label.strip()
    points = route.get("waypoints") or []
    return _vrt_coordinates(points[index].get("position") or {}) if points else "未知"


def _vrt_clock_basis(playback):
    source = playback.get("time_source")
    if source == "operator_constant_speed":
        speed = playback.get("speed_m_s")
        if type(speed) in (int, float) and math.isfinite(speed) and speed > 0:
            return f"假定恒速 {_vrt_number(speed)} m/s 推算（非原始车速）"
        return "假定恒速推算，速度未知"
    if source == "operator_segment_durations":
        return "操作员填写的分段时长"
    # 只承认 mpdb_playback.inspect_timing 和 match_plan 核对过的原始时钟类型。
    if source in ("FRAME.TIME_SECONDS", "FRAME.TIME_S", "meta.rtSampleTimesSeconds",
                  "meta.lauraycsPlatform.rtSampleTimesSeconds",
                  "compute-link-plan.manifest.json:rtSampleTimesSeconds"):
        return f"原始帧时间（{source}）"
    if source in ("meta.rtSampleIntervalSeconds", "meta.lauraycsPlatform.rtSampleIntervalSeconds"):
        return f"原始帧间隔（{source}）"
    return "未知"


def _vrt_observation_lines(observations):
    labels = {"connection_state": "连接状态", "dl_throughput_mbps": "下行吞吐量",
              "ul_throughput_mbps": "上行吞吐量", "playback_position_s": "播放位置"}
    sources = {"simulated": "模拟", "server_measured": "设备实测",
               "diagnostic_measured": "诊断读数", "unverified": "来源未核实"}
    # 只按未舍入的同批次采样时刻匹配。旧记录无播放位置，不从经过时间推算。
    positions = {item["time_s"]: item["value"] for item in observations
                 if item["metric"] == "playback_position_s" and item["provenance"] == "simulated"
                 and type(item.get("time_s")) in (int, float) and math.isfinite(item["time_s"])
                 and item["time_s"] >= 0 and type(item.get("value")) in (int, float)
                 and math.isfinite(item["value"]) and item["value"] >= 0}
    for item in observations:
        metric, value, origin = item["metric"], item["value"], item["provenance"]
        if metric == "connection_state":
            display = "缺测" if value is None else str(value)
        else:
            display = _vrt_number(value, missing="缺测")
        text = f"{labels[metric]} {display} {item['unit']}".strip()
        if origin == "simulated":
            position = positions.get(item["time_s"])
            progress = "模拟播放未知" if position is None else f"模拟播放 {_vrt_number(position)} 秒"
            text = progress if metric == "playback_position_s" else f"{text}，{progress}"
        text += (f"（{sources[origin]}，{item['source']}） 采样时间 {item['sampled_at']}，"
                 f"执行经过 {_vrt_number(item['time_s'])} 秒")
        if origin == "simulated":
            text += "，设备时间未测，未建立与道路的对应关系"
        else:
            for field, name in (("source_frame_time_s", "路线源帧时间"), ("device_playback_time_s", "设备播放时间")):
                clock = item.get(field)
                text += f"，{name} " + ("未知" if clock is None else f"{_vrt_number(clock)} 秒")
        yield text


class PDFGenerator:
    """Service for generating PDF reports"""

    def __init__(self, *, certificate: bool = False):
        # 校准证书仍采用原 CID 策略；普通测试/校准报告使用嵌入字体。
        self.font_name = CJK_FONT if certificate else REPORT_FONT
        self.bold_font_name = CJK_FONT if certificate else REPORT_BOLD_FONT
        self.chart_generator = ChartGenerator()
        self.template_renderer = TemplateRenderer()
        self.styles = getSampleStyleSheet()

        # Add custom styles
        self.styles.add(ParagraphStyle(
            name='ReportTitle',
            parent=self.styles['Heading1'],
            fontSize=24,
            textColor=colors.HexColor('#1f77b4'),
            spaceAfter=30,
            alignment=1  # Center
        ))

        self.styles.add(ParagraphStyle(
            name='SectionTitle',
            parent=self.styles['Heading2'],
            fontSize=16,
            textColor=colors.HexColor('#333333'),
            spaceAfter=12,
            spaceBefore=12
        ))

        self.styles.add(ParagraphStyle(
            name='SubsectionTitle',
            parent=self.styles['Heading3'],
            fontSize=13,
            textColor=colors.HexColor('#555555'),
            spaceAfter=8,
            spaceBefore=8
        ))

        self.styles.add(ParagraphStyle(
            name='MetricValue',
            parent=self.styles['BodyText'],
            fontSize=11,
            textColor=colors.HexColor('#1f77b4'),
            fontName=self.font_name
        ))

        self.styles.add(ParagraphStyle(
            name='PassStatus',
            parent=self.styles['BodyText'],
            fontSize=11,
            textColor=colors.HexColor('#2ca02c'),  # Green
            fontName=self.font_name
        ))

        self.styles.add(ParagraphStyle(
            name='FailStatus',
            parent=self.styles['BodyText'],
            fontSize=11,
            textColor=colors.HexColor('#d62728'),  # Red
            fontName=self.font_name
        ))

        # 覆盖默认与自定义样式；标题使用独立粗体，正文/表格保持嵌入的 regular。
        for style in self.styles.byName.values():
            if hasattr(style, 'fontName'):
                style.fontName = (self.bold_font_name if
                                  style.name.startswith('Heading') or style.name in
                                  {'Title', 'ReportTitle', 'SectionTitle', 'SubsectionTitle'}
                                  else self.font_name)
        self.styles['BodyText'].fontSize = 9
        self.styles['BodyText'].leading = 14

    def generate_report(
        self,
        report_data: Dict[str, Any],
        template: Optional[Dict[str, Any]],
        output_path: str
    ) -> str:
        """
        Generate PDF report

        Args:
            report_data: Report content and test data
            template: Report template configuration (optional - will use defaults if None)
            output_path: Path to save PDF file

        Returns:
            Path to generated PDF file
        """
        try:
            logger.info(f"Generating PDF report: {output_path}")

            # Use empty dict if template is None
            if template is None:
                template = {}

            # Create output directory if needed
            os.makedirs(os.path.dirname(output_path), exist_ok=True)

            # Get page configuration
            page_size = self._get_page_size(template.get('page_size', 'A4'))
            page_orientation = template.get('page_orientation', 'portrait')

            if page_orientation == 'landscape':
                page_size = landscape(page_size)
            else:
                page_size = portrait(page_size)

            # Get margins
            margins = template.get('margins', {})
            left_margin = margins.get('left', 20) * mm
            right_margin = margins.get('right', 20) * mm
            top_margin = margins.get('top', 25) * mm
            bottom_margin = margins.get('bottom', 25) * mm

            # Create PDF document
            doc = SimpleDocTemplate(
                output_path,
                pagesize=page_size,
                leftMargin=left_margin,
                rightMargin=right_margin,
                topMargin=top_margin,
                bottomMargin=bottom_margin,
                title=report_data.get('title', 'Test Report'),
                author=report_data.get('generated_by', 'MIMO OTA System')
            )

            # Build story (document elements)
            story = []
            sections = template.get('sections', [])

            # If no sections defined, auto-generate based on report data
            if not sections:
                sections = self._auto_generate_sections(report_data)

            # P1-47C：自定义模板不能删掉正式证据。只要报告数据含服务端证据摘要，
            # 就强制保留一节；位置优先紧跟执行摘要，避免模板选择造成“证据缺席”。
            sections = list(sections)
            if "vrt_archive_trust_schema_version" in report_data and "observations" in report_data:
                # 没有专用模板或使用旧模板时，也要能核对本次路线、注记和采样。
                required = [("vrt_scenario", 2, "路测场景"), ("vrt_kpi_summary", 4, "虚拟路测采样及判定")]
                if report_data.get("mode") == "digital_twin":
                    required.append(("vrt_events", 9, "时间线注记与网络事件"))
                for kind, order, title in required:
                    if not any(section.get("type") == kind for section in sections):
                        sections.append({"type": kind, "order": order, "title": title})
            if 'parameter_groups' in report_data and not any(
                section.get('type') == 'parameter_groups' for section in sections
            ):
                sections.append({'type': 'parameter_groups', 'order': 1.2,
                                 'title': '测试参数与生效值'})
            # 独立仪器配置是报告内容，不受自定义模板删节影响。
            if report_data.get('instrument_configuration') and not any(
                section.get('type') == 'instrument_configuration' for section in sections
            ):
                sections.append({'type': 'instrument_configuration', 'order': 1.1,
                                 'title': '测试仪器配置'})
            if report_data.get('scpi_evidence') and not any(
                section.get('type') == 'scpi_evidence' for section in sections
            ):
                summary_index = next(
                    (
                        index
                        for index, section in enumerate(sections)
                        if section.get('type') == 'execution_summary'
                    ),
                    None,
                )
                insert_at = summary_index + 1 if summary_index is not None else len(sections)
                if summary_index is not None:
                    evidence_order = float(
                        sections[summary_index].get('order', summary_index)
                    ) + 0.5
                else:
                    numeric_orders = [
                        float(section.get('order', index))
                        for index, section in enumerate(sections)
                    ]
                    evidence_order = max(numeric_orders, default=0.0) + 1.0
                evidence_section = {
                    'type': 'scpi_evidence',
                    'order': evidence_order,
                    'title': 'Instrument Command Evidence (SCPI/AeroBasic)',
                    'page_break_after': True,
                }
                sections.insert(insert_at, evidence_section)

            # Sort sections by order
            sections = sorted(sections, key=lambda x: x.get('order', 999))
            # 强制章节相对于模板实际封面定位，不假定它使用何种 order。
            mandatory = [section for kind in ('instrument_configuration', 'parameter_groups')
                         for section in sections if section.get('type') == kind]
            if mandatory:
                sections = [section for section in sections if section not in mandatory]
                covers = [section for section in sections if section.get('type') == 'cover']
                sections = covers + mandatory + [section for section in sections if section not in covers]

            for index, section in enumerate(sections):
                section_elements = self._generate_section(section, report_data, template)
                story.extend(section_elements)

                # 章节之间只使用一种分隔。分页前再加留白可能独占下一页。
                if index < len(sections) - 1:
                    page_break = section.get('type') == 'cover' or section.get('page_break_after')
                    story.append(PageBreak() if page_break else Spacer(1, 20))

            # Build PDF
            doc.build(story)

            logger.info(f"PDF report generated successfully: {output_path}")
            return output_path

        except Exception as e:
            logger.error(f"Error generating PDF report: {e}")
            raise

    def _generate_section(
        self,
        section_config: Dict[str, Any],
        data: Dict[str, Any],
        template: Dict[str, Any]
    ) -> List:
        """Generate elements for a section"""
        elements = []
        section_type = section_config.get('type', 'text')

        # Add section title
        title = section_config.get('title', '')
        if title and section_type != 'cover':
            elements.append(Paragraph(title, self.styles['SectionTitle']))
            elements.append(Spacer(1, 12))

        # Generate content based on type
        if section_type == 'cover':
            elements.extend(self._generate_cover_page(data, template))
        elif section_type == 'text':
            elements.extend(self._generate_text_section(section_config, data))
        elif section_type == 'table':
            elements.extend(self._generate_table_section(section_config, data))
        elif section_type == 'mixed':
            elements.extend(self._generate_mixed_section(section_config, data, template))
        elif section_type == 'charts':
            elements.extend(self._generate_charts_section(section_config, data, template))
        elif section_type == 'execution_summary':
            elements.extend(self._generate_execution_summary_section(data))
        elif section_type == 'statistics':
            elements.extend(self._generate_statistics_section(data, template))
        elif section_type == 'time_series':
            elements.extend(self._generate_time_series_section(data, template))
        elif section_type == 'logs':
            elements.extend(self._generate_logs_section(data))
        elif section_type == 'step_details':
            elements.extend(self._generate_step_details_section(data, separate_parameters=True))
        elif section_type == 'instrument_configuration':
            elements.extend(self._generate_instrument_configuration_section(data))
        elif section_type == 'parameter_groups':
            elements.extend(self._generate_parameter_groups_section(data))
        elif section_type == 'scpi_evidence':
            elements.extend(self._generate_scpi_evidence_section(data))
        # VRT specific section types
        elif section_type == 'vrt_scenario':
            elements.extend(self._generate_vrt_scenario_section(section_config, data))
        elif section_type == 'vrt_kpi_summary':
            elements.extend(self._generate_vrt_kpi_summary_section(section_config, data))
        elif section_type == 'vrt_phases':
            elements.extend(self._generate_vrt_phases_section(data))
        elif section_type == 'vrt_trajectory':
            elements.extend(self._generate_vrt_trajectory_section(data))
        elif section_type == 'vrt_network_config':
            elements.extend(self._generate_vrt_network_config_section(data))
        elif section_type == 'vrt_events':
            elements.extend(self._generate_vrt_events_section(data))
        # Calibration specific section types
        elif section_type == 'calibration_probe_summary':
            elements.extend(self._generate_calibration_probe_section(data))
        elif section_type == 'calibration_channel_summary':
            elements.extend(self._generate_calibration_channel_section(data))

        return elements

    def _generate_instrument_configuration_section(self, data: Dict[str, Any]) -> List:
        from xml.sax.saxutils import escape
        inventory = data.get('instrument_configuration') or {}
        elements = [Paragraph(escape(inventory.get('notice', '')), self.styles['BodyText']), Spacer(1, 8)]
        labels = {'baseStation': '基站仿真器', 'channelEmulator': '信道仿真器',
                  'positioner': '转台', 'rfSwitch': '射频开关'}
        for row in inventory.get('instruments', []):
            elements.append(Paragraph(labels.get(row.get('category'), '仪器'), self.styles['SubsectionTitle']))
            fields = [('型号', row.get('model')), ('连接地址', row.get('endpoint')),
                      ('Adapter', row.get('adapter')), ('执行模式', '模拟' if row.get('execution_mode') == 'simulated' else row.get('execution_mode')),
                      ('证据说明', row.get('reason'))]
            if row.get('route'):
                fields.extend((key, value) for key, value in row['route'].items())
            rows = [[Paragraph(escape(str(key)), self.styles['BodyText']),
                     Paragraph(escape(str(value)) if value is not None else '未记录 / 不可追溯', self.styles['BodyText'])]
                    for key, value in fields]
            table = Table(rows, colWidths=[100, 340])
            table.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), .3, colors.lightgrey),
                                      ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
            elements.extend([table, Spacer(1, 10)])
        asset = inventory.get('channel_asset') or {}
        if asset:
            elements.append(Paragraph('冻结信道文件', self.styles['SubsectionTitle']))
            for key in ('name', 'canonical_name', 'source_type', 'associated_file_path'):
                if asset.get(key) is not None:
                    elements.append(Paragraph(escape(f'{key}: {asset[key]}'), self.styles['BodyText']))
        return elements

    def _generate_parameter_groups_section(self, data: Dict[str, Any]) -> List:
        from xml.sax.saxutils import escape
        elements = [Paragraph('冻结请求与系统补齐值不代表仪器已生效；已保存配置不证明人工填入；确认生效值只来自同次、非模拟的逐字段确认回执。', self.styles['BodyText']), Spacer(1, 8)]
        cell_style = ParagraphStyle('ParameterCell', parent=self.styles['BodyText'], fontSize=8, leading=11)
        audit = data.get('execution_traceability') or {}
        if audit:
            elements.append(Paragraph('执行事实（不是参数请求）', self.styles['SubsectionTitle']))
            for label, key in (('实际总耗时 (s)', 'duration_s'), ('记录窗口数', 'recorded_window_count'),
                               ('窗口累计实际耗时 (s)', 'window_elapsed_s'), ('窗口来源', 'window_provenance')):
                value = audit.get(key)
                elements.append(Paragraph(escape(f'{label}：{value if value is not None else "未知（不以请求或计划数补真）"}'), self.styles['BodyText']))
            for window in audit.get('window_plan', []):
                elements.append(Paragraph(escape(
                    f"方位 {window['azimuth_deg']}°：请求 {window['requested']} / 计划 {window['planned']} / 记录 {window['recorded']} 个窗口"), self.styles['BodyText']))
            request = audit.get('channel_load_request')
            elements.append(Paragraph('冻结有效信道加载请求（不代表已加载）', self.styles['SubsectionTitle']))
            if request:
                for label, key in (('有效引擎请求', 'effective_engine_mode'), ('加载模式请求', 'requested_load_mode')):
                    elements.append(Paragraph(escape(f'{label}：{request.get(key) or "未冻结或不可核验"}'), self.styles['BodyText']))
            else:
                elements.append(Paragraph('未冻结或不可核验；不由原始引擎字段补真。', self.styles['BodyText']))
        groups = data.get('parameter_groups') or []
        if not groups:
            elements.append(Paragraph('历史未记录有效冻结参数；不从当前配置补真。', self.styles['BodyText']))
        for group in groups:
            elements.append(Paragraph(escape(group['title']), self.styles['SubsectionTitle']))
            rows = [[Paragraph(f'<b>{name}</b>', self.styles['BodyText']) for name in
                     ('参数（单位）', '冻结请求', '来源', '确认生效', '说明')]]
            for row in group['rows']:
                label = row['label'] + (f" ({row['unit']})" if row['unit'] else '')
                rows.append([Paragraph(escape(str(value)), cell_style) for value in
                             (label, row['requested'], row['source'], row['applied'], row['note'])])
            table = Table(rows, colWidths=[90, 85, 75, 60, 130], repeatRows=1)
            table.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), .3, colors.lightgrey),
                                      ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#edf2f7')),
                                      ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
            elements.extend([table, Spacer(1, 10)])
        return elements

    def _auto_generate_sections(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Auto-generate sections based on available report data"""
        sections = []
        order = 0

        # Always add cover page
        sections.append({
            'type': 'cover',
            'order': order,
            'title': ''
        })
        order += 1

        # Add test plan / test case info if available (P1-22 Codex #256:
        # single_execution 的 test_plan dict 装的是 TestCase 信息, 标题与
        # 字段标签按 report_type 换用例口径, 不错标成计划)
        if data.get('test_plan'):
            _is_exec = data.get('report_type') == 'single_execution'
            sections.append({
                'type': 'text',
                'order': order,
                'title': 'Test Case Information' if _is_exec else 'Test Plan Information',
                'content_template': self._get_test_case_template() if _is_exec
                else self._get_test_plan_template()
            })
            order += 1

        # Add execution summary if available
        if data.get('execution_summary'):
            sections.append({
                'type': 'execution_summary',
                'order': order,
                'title': 'Execution Summary',
                'page_break_after': False
            })
            order += 1

        # P1-47C：证据是正式结论的一部分，放在执行摘要之后、统计图表之前。
        if data.get('scpi_evidence'):
            sections.append({
                'type': 'scpi_evidence',
                'order': order,
                'title': 'Instrument Command Evidence (SCPI/AeroBasic)',
                'page_break_after': True,
            })
            order += 1

        # Add statistics section if available
        if data.get('statistics'):
            sections.append({
                'type': 'statistics',
                'order': order,
                'title': 'Statistical Analysis',
                'page_break_after': True
            })
            order += 1

        # Add time series charts if available
        if data.get('time_series') and data.get('chart_data'):
            sections.append({
                'type': 'time_series',
                'order': order,
                'title': 'Time Series Analysis',
                'page_break_after': True
            })
            order += 1

        # Add results table if available
        if data.get('table_data'):
            sections.append({
                'type': 'table',
                'order': order,
                'title': 'Test Results',
                'fields': ['Metric', 'Mean', 'Median', 'Std Dev', 'Min', 'Max', 'Count'],
                'style': 'striped'
            })
            order += 1

        # Add step details if available (NEW)
        if data.get('step_results') or data.get('step_configs'):
            sections.append({
                'type': 'step_details',
                'order': order,
                'title': 'Test Steps Configuration',
                'page_break_after': True
            })
            order += 1

        # Add logs if available (NEW)
        if data.get('logs'):
            sections.append({
                'type': 'logs',
                'order': order,
                'title': 'Execution Logs',
                'page_break_after': True
            })
            order += 1

        return sections

    def _generate_scpi_evidence_section(self, data: Dict[str, Any]) -> List:
        """渲染 E1-E4 分层摘要；原始响应不进入 PDF。"""
        evidence = data.get('scpi_evidence') or {}
        if not evidence:
            return [Paragraph("No instrument evidence available", self.styles['BodyText'])]

        elements: List = []
        verdict = str(evidence.get('formal_verdict', 'unknown')).upper()
        accepted = evidence.get('formal_acceptance') is True
        status_style = self.styles['PassStatus'] if accepted else self.styles['FailStatus']
        elements.append(Paragraph(
            f"<b>Formal verdict:</b> {verdict} &nbsp; "
            f"<b>Reason:</b> {escape(str(evidence.get('reason', 'N/A')))}",
            status_style,
        ))
        elements.append(Spacer(1, 10))

        rows = [[
            Paragraph('<b>Requirement</b>', self.styles['BodyText']),
            Paragraph('<b>Instrument</b>', self.styles['BodyText']),
            Paragraph('<b>Level</b>', self.styles['BodyText']),
            Paragraph('<b>Verdict</b>', self.styles['BodyText']),
            Paragraph('<b>Exchange IDs</b>', self.styles['BodyText']),
        ]]
        bundles = (
            evidence.get('executions')
            if isinstance(evidence.get('executions'), list)
            else [evidence]
        )
        for bundle in bundles:
            if not isinstance(bundle, dict):
                continue
            execution_id = str(bundle.get('execution_id', ''))
            items = bundle.get('items') if isinstance(bundle.get('items'), list) else []
            for item in items:
                if not isinstance(item, dict):
                    continue
                requirement = str(item.get('requirement_id', 'N/A'))
                if execution_id:
                    requirement = f"{execution_id[:8]}: {requirement}"
                rows.append([
                    Paragraph(escape(requirement), self.styles['BodyText']),
                    Paragraph(escape(str(item.get('instrument', 'N/A'))), self.styles['BodyText']),
                    Paragraph(escape(str(item.get('evidence_level', 'N/A'))), self.styles['BodyText']),
                    Paragraph(escape(str(item.get('verdict', 'N/A'))), self.styles['BodyText']),
                    Paragraph(escape(', '.join(map(str, item.get('exchange_ids') or []))), self.styles['BodyText']),
                ])
        if len(rows) == 1:
            rows.append([
                Paragraph('No captured item', self.styles['BodyText']),
                '', '', '', '',
            ])
        table = Table(rows, repeatRows=1, colWidths=[42*mm, 27*mm, 18*mm, 23*mm, 55*mm])
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1f77b4')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('FONTNAME', (0, 0), (-1, -1), self.font_name),
            ('FONTSIZE', (0, 0), (-1, -1), 8),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f0f0f0')]),
        ]))
        elements.append(table)
        elements.append(Spacer(1, 10))
        elements.append(Paragraph(
            "Evidence levels: E1 transport, E2 accepted/read back, "
            "E3 applied state, E4 business outcome. Raw replies remain in scpi.log; "
            "the report stores only sanitized summaries and exchange identifiers.",
            self.styles['BodyText'],
        ))
        return elements

    def _get_test_case_template(self) -> str:
        """single_execution 报告: test_plan dict 装的是 TestCase 信息 (ARCH-1
        后 MIMO_OTA 执行不挂计划), 字段标签用用例口径。"""
        return """
<b>Test Case:</b> {{ test_plan.name }}

<b>Description:</b> {{ test_plan.description or 'N/A' }}

<b>Status:</b> {{ test_plan.status }}

<b>Created By:</b> {{ test_plan.created_by }}
"""

    def _get_test_plan_template(self) -> str:
        """Get template for test plan information"""
        return """
<b>Test Plan:</b> {{ test_plan.name }}

<b>Description:</b> {{ test_plan.description or 'N/A' }}

<b>Status:</b> {{ test_plan.status }}

<b>Created By:</b> {{ test_plan.created_by }}

<b>Created At:</b> {{ test_plan.created_at }}
"""

    def _generate_cover_page(
        self,
        data: Dict[str, Any],
        template: Dict[str, Any]
    ) -> List:
        """Generate cover page"""
        elements = []

        # Add logo if specified
        logo_path = template.get('logo_path')
        if logo_path and os.path.exists(logo_path):
            logo = Image(logo_path, width=100, height=100)
            logo.hAlign = 'CENTER'
            elements.append(logo)
            elements.append(Spacer(1, 30))

        # Report title
        title = data.get('title', 'Test Report')
        elements.append(Paragraph(escape(str(title)), self.styles['ReportTitle']))
        elements.append(Spacer(1, 50))

        # Extract test plan name from nested data if available
        test_plan_name = 'N/A'
        dut_info = 'N/A'
        if data.get('test_plan'):
            test_plan = data['test_plan']
            test_plan_name = test_plan.get('name', 'N/A')
            if test_plan.get('dut_info'):
                dut_info_dict = test_plan['dut_info']
                if isinstance(dut_info_dict, dict):
                    dut_info = dut_info_dict.get('model', dut_info_dict.get('name', str(dut_info_dict)))
                else:
                    dut_info = str(dut_info_dict)

        # P1-22: Test Plan 行按 report_type 分流 (Codex #256: 不能按名字有无判
        # — MIMO_OTA 自动路径恒带名字, 但那是 TestCase 名不是计划名, 恒真分支
        # 会把用例错标成 Test Plan)。execution 类 → 「测试用例」口径; 计划类
        # 标准报告保留 Test Plan 真名 (Codex #255 R2 scope)。
        if data.get('report_type') == 'single_execution':
            plan_row = ['测试用例:',
                        test_plan_name if test_plan_name != 'N/A' else '用例执行']
        else:
            plan_row = ['Test Plan:', test_plan_name]

        # Metadata table
        if 'vrt_archive_trust_schema_version' in data:
            date_row = ['归档时间（UTC）:', data['generated_at']]
        else:
            date_row = ['Report Date:', data.get('generated_at', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))]
        metadata = [
            date_row,
            plan_row,
            ['Report Type:', data.get('report_type', 'Standard')],
            ['Generated By:', data.get('generated_by', 'System')],
        ]

        if 'vrt_archive_trust_schema_version' in data:
            metadata.append(['执行编号:', data.get("execution_id") or "未知"])

        if dut_info != 'N/A':
            metadata.append(['Device Under Test:', dut_info])

        # Add execution summary if available
        if data.get('execution_summary'):
            exec_summary = data['execution_summary']
            metadata.append(['Total Executions:', str(exec_summary.get('total_executions', 0))])
            # ⚠️ pass_rate 现在可能是 None（一条 KPI 都没有可信判决时，P1-48）——
            #    直接 f"{None:.1f}%" 会 TypeError 把整份 PDF 弄崩。
            pass_rate = exec_summary.get('pass_rate')
            metadata.append(['Pass Rate:',
                             "未判定" if pass_rate is None else f"{pass_rate:.1f}%"])

        table = Table(metadata, colWidths=[140, 300])
        table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (-1, -1), self.font_name),
            ('FONTSIZE', (0, 0), (-1, -1), 12),
            ('TEXTCOLOR', (0, 0), (0, -1), colors.HexColor('#666666')),
            ('ALIGN', (0, 0), (0, -1), 'RIGHT'),
            ('ALIGN', (1, 0), (1, -1), 'LEFT'),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 10),
        ]))

        elements.append(table)

        return elements

    def _generate_text_section(
        self,
        config: Dict[str, Any],
        data: Dict[str, Any]
    ) -> List:
        """Generate text section"""
        elements = []

        # Render template if present
        content_template = config.get('content_template')
        if content_template:
            content = self.template_renderer.render_template(content_template, data)
        else:
            content = data.get('content', '')

        # Convert to paragraphs
        paragraphs = content.split('\n\n')
        for para in paragraphs:
            if para.strip():
                elements.append(Paragraph(para, self.styles['BodyText']))
                elements.append(Spacer(1, 12))

        return elements

    def _generate_table_section(
        self,
        config: Dict[str, Any],
        data: Dict[str, Any]
    ) -> List:
        """Generate table section"""
        elements = []

        fields = config.get('fields', [])
        table_data = data.get('table_data', [])

        if not table_data:
            elements.append(Paragraph("No data available", self.styles['BodyText']))
            return elements

        # Build table data with headers
        table_rows = [[Paragraph(f'<b>{field}</b>', self.styles['BodyText']) for field in fields]]

        for row in table_data:
            table_row = []
            for field in fields:
                value = row.get(field, 'N/A')
                table_row.append(Paragraph(str(value), self.styles['BodyText']))
            table_rows.append(table_row)

        # Create table
        table = Table(table_rows, repeatRows=1)

        # Apply style
        table_style = config.get('style', 'striped')
        if table_style == 'striped':
            style = [
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1f77b4')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('FONTNAME', (0, 0), (-1, -1), self.font_name),
                ('FONTSIZE', (0, 0), (-1, -1), 10),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f0f0f0')]),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
                ('TOPPADDING', (0, 0), (-1, -1), 8),
            ]
        else:
            style = [
                ('GRID', (0, 0), (-1, -1), 1, colors.black),
                ('FONTSIZE', (0, 0), (-1, -1), 10),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ]

        table.setStyle(TableStyle(style))
        elements.append(table)

        return elements

    def _generate_mixed_section(
        self,
        config: Dict[str, Any],
        data: Dict[str, Any],
        template: Dict[str, Any]
    ) -> List:
        """Generate mixed content section (text + charts + tables)"""
        elements = []

        # Add description
        if 'description' in data:
            elements.append(Paragraph(data['description'], self.styles['BodyText']))
            elements.append(Spacer(1, 12))

        # Add charts
        if config.get('include_charts', False):
            chart_data = data.get('chart_data', {})
            chart_configs = template.get('chart_configs', {})

            for chart_id, chart_config in chart_configs.items():
                if chart_id in chart_data:
                    chart_elements = self._generate_chart(chart_id, chart_data[chart_id], chart_config)
                    elements.extend(chart_elements)

        # Add tables
        if config.get('include_tables', False) and 'table_data' in data:
            # Use table_configs from template instead of section config
            table_configs = template.get('table_configs', {})

            # Use the first available table config or default to results_table
            if table_configs:
                table_config_key = list(table_configs.keys())[0]
                table_config = table_configs[table_config_key]

                # Build a config dict with fields from table_configs
                table_section_config = {
                    'title': config.get('title', ''),
                    'fields': table_config.get('columns', []),
                    'style': table_config.get('style', 'striped')
                }
                table_elements = self._generate_table_section(table_section_config, data)
                elements.extend(table_elements)

        return elements

    def _generate_charts_section(
        self,
        config: Dict[str, Any],
        data: Dict[str, Any],
        template: Dict[str, Any]
    ) -> List:
        """Generate charts section"""
        elements = []

        chart_configs = template.get('chart_configs', {})
        chart_data = data.get('chart_data', {})

        for chart_id, chart_config in chart_configs.items():
            if chart_id in chart_data:
                chart_elements = self._generate_chart(chart_id, chart_data[chart_id], chart_config)
                elements.extend(chart_elements)
                elements.append(Spacer(1, 20))

        return elements

    def _generate_chart(
        self,
        chart_id: str,
        chart_data: Dict[str, Any],
        chart_config: Dict[str, Any]
    ) -> List:
        """Generate a single chart"""
        elements = []

        try:
            # Generate chart based on type
            chart_type = chart_config.get('type', 'line')
            chart_bytes = None

            if chart_type == 'line':
                chart_bytes = self.chart_generator.generate_line_chart(chart_data, chart_config)
            elif chart_type == 'bar' or chart_type == 'grouped_bar':
                chart_bytes = self.chart_generator.generate_bar_chart(chart_data, chart_config)
            elif chart_type == 'scatter':
                chart_bytes = self.chart_generator.generate_scatter_plot(chart_data, chart_config)
            elif chart_type == 'heatmap':
                chart_bytes = self.chart_generator.generate_heatmap(chart_data, chart_config)
            elif chart_type == 'time_series_anomaly':
                chart_bytes = self.chart_generator.generate_time_series_with_anomalies(chart_data, chart_config)
            elif chart_type == 'box_plot':
                chart_bytes = self.chart_generator.generate_statistics_box_plot(chart_data, chart_config)
            elif chart_type == 'radar':
                chart_bytes = self.chart_generator.generate_performance_radar(chart_data, chart_config)
            elif chart_type == 'comparison_bar':
                chart_bytes = self.chart_generator.generate_comparison_bar(chart_data, chart_config)
            else:
                logger.warning(f"Unknown chart type: {chart_type}")
                return elements

            if chart_bytes:
                # Convert bytes to Image
                img_buffer = BytesIO(chart_bytes)
                # Adjust size based on chart type
                if chart_type == 'radar':
                    img = Image(img_buffer, width=350, height=350)
                elif chart_type in ('time_series_anomaly', 'box_plot', 'comparison_bar'):
                    img = Image(img_buffer, width=450, height=280)
                else:
                    img = Image(img_buffer, width=400, height=250)
                img.hAlign = 'CENTER'
                elements.append(img)

        except Exception as e:
            logger.error(f"Error generating chart {chart_id}: {e}")
            elements.append(Paragraph(f"Error generating chart: {chart_id}", self.styles['BodyText']))

        return elements

    def _get_page_size(self, size_name: str):
        """Get page size from name"""
        sizes = {
            'A4': A4,
            'LETTER': LETTER,
        }
        return sizes.get(size_name.upper(), A4)

    def _generate_execution_summary_section(self, data: Dict[str, Any]) -> List:
        """Generate execution summary section with pass/fail statistics"""
        elements = []

        exec_summary = data.get('execution_summary', {})
        if not exec_summary:
            elements.append(Paragraph("No execution data available", self.styles['BodyText']))
            return elements

        # Create summary statistics table
        total = exec_summary.get('total_executions', 0)
        passed = exec_summary.get('passed', 0)
        failed = exec_summary.get('failed', 0)
        pending = exec_summary.get('pending', 0)
        pass_rate = exec_summary.get('pass_rate')   # 可能为 None（见封面页说明）
        duration = exec_summary.get('total_duration_sec')

        # Format duration
        if 'vrt_archive_trust_schema_version' in data:
            duration_str = f"{_vrt_number(duration)} 秒" if duration is not None else "未知"
        elif duration is None:
            duration_str = "N/A"
        elif duration >= 3600:
            duration_str = f"{duration/3600:.1f} hours"
        elif duration >= 60:
            duration_str = f"{duration/60:.1f} minutes"
        else:
            duration_str = f"{duration:.1f} seconds"

        summary_data = [
            ['Metric', 'Value'],
            ['Total Executions', str(total)],
            ['Passed', Paragraph(f'<font color="green">{passed}</font>', self.styles['BodyText'])],
            ['Failed', Paragraph(f'<font color="red">{failed}</font>', self.styles['BodyText'])],
            ['Pending', str(pending)],
            ['Pass Rate', "未判定" if pass_rate is None else f"{pass_rate:.1f}%"],
            ['实际耗时' if 'vrt_archive_trust_schema_version' in data else 'Total Duration', duration_str],
        ]

        # P1-48: 跑完但一条可信判决都没有的执行既不算 passed 也不算 failed
        # 更不是 pending —— 显式列出来，否则 total 跟三类之和对不上，
        # 读者只会以为报告算错了。旧数据没有这些键，缺省 0 就不显示。
        #
        # ⚠️ 「未判定」跟「未完成」分两行（外审 P2）：前者是测完了但结果不可信，
        # 后者是根本没测完（例如被 stop 掉）。混成一行会把没测完的执行
        # 说成「测完了但不可信」。
        undetermined = exec_summary.get('undetermined', 0)
        incomplete = exec_summary.get('incomplete', 0)
        if incomplete:
            summary_data.insert(-2, ['未完成 (Incomplete)', str(incomplete)])
        if undetermined:
            summary_data.insert(-2, ['未判定 (Undetermined)', str(undetermined)])

        # Add time range if available
        first_exec = exec_summary.get('first_execution')
        last_exec = exec_summary.get('last_execution')
        if first_exec:
            summary_data.append(['First Execution', str(first_exec)[:19]])
        if last_exec:
            summary_data.append(['Last Execution', str(last_exec)[:19]])

        table = Table(summary_data, colWidths=[150, 200])
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1f77b4')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('FONTNAME', (0, 0), (-1, -1), self.font_name),
            ('FONTNAME', (0, 1), (0, -1), self.font_name),
            ('FONTSIZE', (0, 0), (-1, -1), 11),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f5f5f5')]),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 8),
        ]))

        elements.append(table)

        # Add pass/fail visualization bar if we have data
        if total > 0:
            elements.append(Spacer(1, 20))
            elements.append(Paragraph("<b>Pass/Fail Distribution</b>", self.styles['SubsectionTitle']))

            # Create a simple visual bar using table
            pass_width = int((passed / total) * 300)
            fail_width = int((failed / total) * 300)
            # ⚠️ 第三块的**数字和宽度必须同源**（P1-48 外审 P1）。
            # 原来宽度取余量、图例数字取 `pending` 字段 —— 两者不同源，
            # 于是「total=1、passed/failed/pending 全 0」的未判定执行会画出
            # **满宽灰条**，图例却写 `Pending (0)`，自相矛盾。
            # 余量里除了 pending，还有第四态 undetermined（跑完但无可信判决）
            # 与 incomplete（没跑完），所以第三块统称「未判定 / 未完成 / 等待」，
            # 三者在上面的摘要表格里分行列出。
            other = max(total - passed - failed, 0)
            pending_width = 300 - pass_width - fail_width

            bar_data = [['', '', '']]
            bar_table = Table(
                bar_data,
                colWidths=[max(pass_width, 1), max(fail_width, 1), max(pending_width, 1)]
            )
            bar_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (0, 0), colors.HexColor('#2ca02c')),  # Green for pass
                ('BACKGROUND', (1, 0), (1, 0), colors.HexColor('#d62728')),  # Red for fail
                ('BACKGROUND', (2, 0), (2, 0), colors.HexColor('#cccccc')),  # Gray for pending
                ('MINROWHEIGHT', (0, 0), (-1, -1), 25),
            ]))
            elements.append(bar_table)

            # Legend
            legend_text = f"<font color='#2ca02c'>■</font> Passed ({passed}) &nbsp;&nbsp; "
            legend_text += f"<font color='#d62728'>■</font> Failed ({failed}) &nbsp;&nbsp; "
            legend_text += f"<font color='#cccccc'>■</font> 未判定 / 未完成 / 等待 ({other})"
            elements.append(Spacer(1, 5))
            elements.append(Paragraph(legend_text, self.styles['BodyText']))

        return elements

    def _generate_statistics_section(
        self,
        data: Dict[str, Any],
        template: Dict[str, Any]
    ) -> List:
        """Generate statistics section with charts and tables"""
        elements = []

        statistics = data.get('statistics', {})
        if not statistics:
            elements.append(Paragraph("No statistical data available", self.styles['BodyText']))
            return elements

        # Add statistics comparison chart (bar chart with means and std)
        chart_data = data.get('chart_data', {})
        if 'statistics_comparison' in chart_data:
            elements.append(Paragraph("<b>Metrics Overview</b>", self.styles['SubsectionTitle']))
            elements.append(Spacer(1, 10))

            chart_config = {
                'type': 'comparison_bar',
                'title': 'Statistics Comparison',
                'x_axis': {'label': 'Metric'},
                'y_axis': {'label': 'Value'},
                'show_values': True
            }
            chart_elements = self._generate_chart(
                'statistics_comparison',
                chart_data['statistics_comparison'],
                chart_config
            )
            elements.extend(chart_elements)
            elements.append(Spacer(1, 20))

        # Add detailed statistics table
        elements.append(Paragraph("<b>Detailed Statistics</b>", self.styles['SubsectionTitle']))
        elements.append(Spacer(1, 10))

        # Build statistics table
        table_rows = [[
            Paragraph('<b>Metric</b>', self.styles['BodyText']),
            Paragraph('<b>Mean</b>', self.styles['BodyText']),
            Paragraph('<b>Median</b>', self.styles['BodyText']),
            Paragraph('<b>Std Dev</b>', self.styles['BodyText']),
            Paragraph('<b>Min</b>', self.styles['BodyText']),
            Paragraph('<b>Max</b>', self.styles['BodyText']),
            Paragraph('<b>Count</b>', self.styles['BodyText']),
        ]]

        for metric_name, stats in statistics.items():
            if isinstance(stats, dict):
                table_rows.append([
                    Paragraph(escape(metric_name), self.styles['BodyText']),
                    *(_vrt_number(stats.get(key), missing="未提供") if 'vrt_archive_trust_schema_version' in data
                      else f"{stats[key]:.3f}" if stats.get(key) is not None else "未提供"
                      for key in ("mean", "median", "std", "min", "max")),
                    str(stats["count"]) if stats.get("count") is not None else "未提供",
                ])

        if len(table_rows) > 1:
            table = Table(table_rows, repeatRows=1)
            table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1f77b4')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('FONTNAME', (0, 0), (-1, -1), self.font_name),
                ('FONTSIZE', (0, 0), (-1, -1), 9),
                ('ALIGN', (1, 0), (-1, -1), 'RIGHT'),
                ('ALIGN', (0, 0), (0, -1), 'LEFT'),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f5f5f5')]),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                ('TOPPADDING', (0, 0), (-1, -1), 6),
            ]))
            elements.append(table)

        # Add box plot for distribution visualization if we have measurements
        measurements = data.get('measurements', {})
        if measurements:
            elements.append(Spacer(1, 20))
            elements.append(Paragraph("<b>Value Distribution</b>", self.styles['SubsectionTitle']))
            elements.append(Spacer(1, 10))

            box_data = {
                'metrics': list(measurements.keys())[:8],  # Limit to 8 metrics for readability
                'values': {k: v for k, v in list(measurements.items())[:8]}
            }
            box_config = {
                'type': 'box_plot',
                'title': 'Metric Value Distribution',
                'show_mean': True
            }
            chart_elements = self._generate_chart('box_plot', box_data, box_config)
            elements.extend(chart_elements)

        return elements

    def _generate_time_series_section(
        self,
        data: Dict[str, Any],
        template: Dict[str, Any]
    ) -> List:
        """Generate time series section with anomaly detection charts"""
        elements = []

        time_series = data.get('time_series', [])
        chart_data = data.get('chart_data', {})

        if not time_series and not chart_data:
            elements.append(Paragraph("No time series data available", self.styles['BodyText']))
            return elements

        # Find time series chart data
        time_series_charts = {k: v for k, v in chart_data.items() if k.startswith('time_series_')}

        if not time_series_charts:
            elements.append(Paragraph("No time series charts available", self.styles['BodyText']))
            return elements

        # Generate charts for each metric
        for chart_id, ts_data in time_series_charts.items():
            metric_name = chart_id.replace('time_series_', '')

            elements.append(Paragraph(f"<b>{metric_name}</b>", self.styles['SubsectionTitle']))
            elements.append(Spacer(1, 10))

            chart_config = {
                'type': 'time_series_anomaly',
                'title': f'{metric_name} Over Time',
                'metric_name': metric_name,
                'x_axis': {'label': 'Time'},
                'y_axis': {'label': metric_name}
            }
            chart_elements = self._generate_chart(chart_id, ts_data, chart_config)
            elements.extend(chart_elements)
            elements.append(Spacer(1, 15))

            # Add anomaly summary if there are anomalies
            anomaly_indices = ts_data.get('anomaly_indices', [])
            if anomaly_indices:
                anomaly_count = len(anomaly_indices)
                total_points = len(ts_data.get('values', []))
                anomaly_rate = (anomaly_count / total_points * 100) if total_points > 0 else 0

                elements.append(Paragraph(
                    f"<i>Detected {anomaly_count} anomalies ({anomaly_rate:.1f}% of data points)</i>",
                    self.styles['BodyText']
                ))
                elements.append(Spacer(1, 20))

        return elements

    def _generate_logs_section(self, data: Dict[str, Any]) -> List:
        """Generate execution logs section"""
        elements = []
        logs = data.get('logs', [])
        
        if not logs:
            elements.append(Paragraph("No execution logs available", self.styles['BodyText']))
            return elements

        # Log table header
        table_rows = [[
            Paragraph('<b>Time</b>', self.styles['BodyText']),
            Paragraph('<b>Level</b>', self.styles['BodyText']),
            Paragraph('<b>Source</b>', self.styles['BodyText']),
            Paragraph('<b>Message</b>', self.styles['BodyText']),
        ]]

        for log in logs:
            # Format timestamp
            timestamp_str = str(log.get('timestamp', ''))
            if 'T' in timestamp_str:
                timestamp_str = timestamp_str.replace('T', ' ')[:19]
            
            # Color code level
            level = log.get('level', 'INFO')
            level_color = "black"
            if level == 'ERROR':
                level_color = "red"
            elif level == 'WARNING':
                level_color = "orange"
                
            table_rows.append([
                Paragraph(timestamp_str, self.styles['BodyText']),
                Paragraph(f'<font color="{level_color}">{level}</font>', self.styles['BodyText']),
                Paragraph(log.get('source', '-'), self.styles['BodyText']),
                Paragraph(log.get('message', ''), self.styles['BodyText']),
            ])

        if len(table_rows) > 1:
            table = Table(table_rows, colWidths=[90, 50, 60, 250], repeatRows=1)
            table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#666666')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('FONTNAME', (0, 0), (-1, -1), self.font_name),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ]))
            elements.append(table)

        return elements

    def _generate_step_details_section(self, data: Dict[str, Any], *, separate_parameters=False) -> List:
        """Generate detailed step configuration section"""
        elements = []
        
        # Try to get steps from step_results (General) or step_configs (VRT)
        steps = data.get('step_results') or data.get('step_configs') or []
        
        if not steps:
            elements.append(Paragraph("No step configuration available", self.styles['BodyText']))
            return elements

        for i, step in enumerate(steps):
            if separate_parameters and 'parameter_groups' in data and step.get('phase') in ('execution_traceability', 'parameter_groups'):
                continue
            # Step Header
            step_name = step.get('name') or step.get('step_name') or f"Step {i+1}"
            elements.append(Paragraph(
                f"{i+1}. {escape(str(step_name))}",
                self.styles['SubsectionTitle'],
            ))
            
            # Parameters Table
            params = step.get('parameters', {})
            if params:
                param_rows = [[
                    Paragraph('<b>Parameter</b>', self.styles['BodyText']),
                    Paragraph('<b>Value</b>', self.styles['BodyText'])
                ]]
                
                for k, v in params.items():
                    # Handle nested dict/list in values
                    val_str = str(v)
                    if isinstance(v, (dict, list)):
                        import json
                        try:
                            val_str = json.dumps(v, ensure_ascii=False)
                        except (TypeError, ValueError) as e:
                            logger.warning(f"Failed to serialize parameter '{k}': {e}")
                            val_str = str(v)
                            
                    param_rows.append([
                        Paragraph(escape(str(k)), self.styles['BodyText']),
                        Paragraph(escape(val_str), self.styles['BodyText'])
                    ])
                
                if len(param_rows) > 1:
                    table = Table(param_rows, colWidths=[150, 300])
                    table.setStyle(TableStyle([
                        ('FONTNAME', (0, 0), (-1, -1), self.font_name),
                        ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
                        ('BACKGROUND', (0, 0), (0, -1), colors.whitesmoke),
                        ('FONTSIZE', (0, 0), (-1, -1), 9),
                        ('PADDING', (0, 0), (-1, -1), 4),
                    ]))
                    elements.append(table)
            else:
                elements.append(Paragraph("<i>No parameters configured</i>", self.styles['BodyText']))
            
            elements.append(Spacer(1, 10))

        return elements

    # ==================== VRT Specific Section Generators ====================

    def _generate_vrt_scenario_section(
        self,
        section_config: Dict[str, Any],
        data: Dict[str, Any]
    ) -> List:
        """Generate VRT scenario information section"""
        elements = []

        scenario = data.get('scenario', {})
        if not scenario and 'scenario_name' in data:
            # Fallback: construct from flat data
            scenario = {
                'name': data.get('scenario_name', 'Unknown'),
                'category': data.get('category', 'N/A'),
                'description': data.get('description', ''),
            }

        if not scenario:
            elements.append(Paragraph("<i>No scenario information available</i>", self.styles['BodyText']))
            return elements

        # Scenario info table
        info_rows = [
            [Paragraph('<b>Property</b>', self.styles['BodyText']),
             Paragraph('<b>Value</b>', self.styles['BodyText'])]
        ]

        field_mapping = {
            'name': 'Scenario Name',
            'category': 'Category',
            'description': 'Description',
            'duration_s': 'Duration (s)',
            'total_distance_km': 'Distance (km)',
            'average_speed_kmh': 'Avg Speed (km/h)',
            'max_speed_kmh': 'Max Speed (km/h)',
        }

        for key, label in field_mapping.items():
            value = scenario.get(key)
            if value is not None:
                info_rows.append([
                    Paragraph(label, self.styles['BodyText']),
                    Paragraph(escape(_vrt_number(value) if type(value) in (int, float) else str(value)), self.styles['BodyText'])
                ])

        if len(info_rows) > 1:
            table = Table(info_rows, colWidths=[150, 350])
            table.setStyle(TableStyle([
                ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1565c0')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('BACKGROUND', (0, 1), (0, -1), colors.whitesmoke),
                ('FONTSIZE', (0, 0), (-1, -1), 10),
                ('PADDING', (0, 0), (-1, -1), 6),
            ]))
            elements.append(table)

        # 报告顶层的路线摘要不含航点，不能用当前工作台的场景补历史执行。
        setup_key = {"digital_twin": "simulation_input", "ota": "ota_setup",
                     "conducted": "conducted_setup"}.get(data.get("mode"))
        snapshot = (data.get(setup_key) or {}).get("scenario_snapshot") or {}
        route = snapshot.get("route") or {}
        start = _vrt_endpoint(route, "start_location", 0)
        end = _vrt_endpoint(route, "end_location", -1)
        duration = _vrt_number(route.get("duration_s"))
        count = len(route["waypoints"]) if route.get("waypoints") is not None else "未知"
        for line in (f"场景路线时长 {duration} 秒，航点数 {count}", f"起点：{start}", f"终点：{end}"):
            elements.append(Paragraph(escape(line), self.styles['BodyText']))

        return elements

    def _generate_vrt_kpi_summary_section(
        self,
        section_config: Dict[str, Any],
        data: Dict[str, Any]
    ) -> List:
        """Generate VRT KPI summary section with pass/fail indicators"""
        elements = []

        terminal = {"failed": "执行失败", "stopped": "执行中止", "completed": "执行完成"}
        if data.get("status") in terminal:
            elements.append(Paragraph(terminal[data["status"]], self.styles["BodyText"]))
        if data.get("mode") == "digital_twin":
            elements.append(Paragraph("数字孪生模拟回放。以下模拟样本不参与正式性能判定。", self.styles["BodyText"]))
            inputs = data.get("simulation_input") or {}
            if inputs:
                seed = (inputs.get("model_parameters") or {}).get("seed", "未知")
                model = inputs.get("model_version", "未知")
                speed = _vrt_number(inputs.get("acceleration_factor"))
                details = f"模型版本 {model}，随机种子 {seed}，回放倍率 {speed}。"
                elements.append(Paragraph(escape(details), self.styles["BodyText"]))
            timeline = data.get("simulation_timeline") or {}
            basis = inputs.get("playback_basis")
            basis_text = {"timed_demo": "场景预设时间（定时演示）",
                          "source_spatiotemporal": "原始帧时间（软件模型回放）"}.get(basis, "未知")
            elements.append(Paragraph(f"播放时间依据：{basis_text}", self.styles["BodyText"]))
            progress = data.get("twin_playback")
            if progress:
                reason = {"natural": "自然结束", "manual": "主动补全", "stopped": "提前停止",
                          "interrupted": "服务中断"}.get(progress.get("finish_reason"), "结束原因未知")
                detail = (f"{reason}，播放时长 {_vrt_number(progress.get('playback_s'))} 秒，"
                          f"实际耗时 {_vrt_number(progress.get('wall_time_s'))} 秒。")
                elements.append(Paragraph(escape(detail), self.styles["BodyText"]))
            for point in timeline.get("points", []):
                text = (f"路线时刻 {_vrt_number(point.get('source_frame_time_s'))} 秒，"
                        f"模拟下行吞吐量 {_vrt_number(point.get('dl_throughput_mbps'), missing='缺测')} Mbps")
                elements.append(Paragraph(escape(text), self.styles["BodyText"]))
        setup = data.get("conducted_setup") or data.get("ota_setup")
        ota = data.get("ota_setup")
        if ota:
            elements.append(Paragraph("OTA 模拟运行，模拟样本不参与正式性能判定；真实暗室现场待验。", self.styles["BodyText"]))
            chamber = ota.get("chamber") or {}
            elements.append(Paragraph(escape(f"暗室：{chamber.get('name') or '未登记'}"), self.styles["BodyText"]))
            for probe in ota.get("probe_mapping", []):
                detail = (f"探头 {probe['probe_id']}，输出端口 {probe['output_port']}，"
                          f"极化 {probe['polarization']}，位置 {probe['position']}")
                elements.append(Paragraph(escape(detail), self.styles["BodyText"]))
            calibration = ota.get("calibration")
            if calibration:
                elements.append(Paragraph(escape(f"OTA 模拟校准范围：{calibration}"), self.styles["BodyText"]))
        if setup:
            asset = setup.get("asset") or {}
            binding = setup.get("binding") or {}
            details = [f"场景版本：{setup.get('scenario_version') or '未知'}",
                       f"实验室：{setup.get('lab_name') or '未知'}",
                       f"资产：{asset.get('name') or '未登记'}"]
            road = setup.get("road_project") or {}
            playback = setup.get("playback") or {}
            preset = setup.get("scenario_snapshot") or {}
            settings = setup.get("test_settings") or {}
            network = preset.get("network") or {}
            network = {**network, **network_overrides(settings, network)}
            if settings.get("center_frequency_mhz") is not None:
                details.append(f"本次申请中心频率 {settings['center_frequency_mhz']} MHz")
            if setup.get("ready") is False:
                details.extend(str(reason) for reason in setup.get("reasons", []))
            frequency = setup.get("operating_frequency_mhz")
            if frequency is not None:
                details.append(f"核对用中心频率 {frequency} MHz")
            traffic = settings.get("traffic") or preset.get("traffic") or {}
            if road:
                details.append(f"道路工程 {playback.get('project_name') or '未知'}，版本 {road.get('version') or '未知'}")
                details.append(f"工程包 SHA-256 {playback.get('package_sha256') or '未知'}")
                if playback.get("source_kind") == "standard_cdl_conducted":
                    model = playback["model_settings"]
                    if not model.get("ray_angles"):
                        details.append("历史工程未记录生成时的子径偏移表，无法从原包复核该表。")
                    details.extend([f"标准 CDL-C 端口信道：{model['standard']}；下行四发两收，仅模拟播放。",
                                    f"目标均方根时延扩展 {model['delay_spread_ns']} ns（{model['delay_spread_source']}）；"
                                    f"车速 {_vrt_number(model['speed_kmh'])} km/h，工程时长 {_vrt_number(model['duration_s'])} 秒，随机种子 {model['seed']}。",
                                    f"每路 {playback['response_count']} 个响应，更新率 {playback['rate_hz']} Hz。{model['power_reference']}。"])
                else:
                    frames = playback.get("source_frames")
                    details.append(f"工程登记的源帧数 {frames} 帧" if frames is not None else "工程登记的源帧数未知")
                    span = playback.get("source_duration_s")
                    details.append(f"源轨迹时长 {_vrt_number(span)} 秒" if span is not None else "源轨迹时长未核验")
                    details.append(f"工程时间依据：{_vrt_clock_basis(playback)}")
            if playback:
                details.append(f"计划从 {_vrt_number(playback.get('start_s'))} 秒开始，播放 {_vrt_number(playback.get('duration_s'))} 秒")
                details.append(f"播放窗口依据：{playback.get('duration_source') or '未知'}")
            if network:
                details.append(f"本次网络 {network.get('type') or '未知'}，频段 {network.get('band') or '未知'}，"
                               f"带宽 {network.get('bandwidth_mhz', '未知')} MHz")
            terminal = settings.get("terminal_protocol") or (network or {}).get("terminal_protocol")
            if terminal:
                details.append(f"本次登记的终端协议 {terminal}")
            if traffic:
                details.append(f"业务目标 {traffic.get('type') or '未知'}，方向 {traffic.get('direction') or '未知'}")
                if traffic.get("data_rate_mbps") is not None:
                    details.append(f"目标速率 {_vrt_number(traffic['data_rate_mbps'])} Mbps")
            targets = settings.get("kpi_definitions")
            if targets is None:
                targets = preset.get("kpi_definitions")
            for target in targets or []:
                unit = target.get("unit") or ""
                parts = [f"指标目标 {target.get('kpi_type') or '未知'} {_vrt_number(target.get('target_value'))} {unit}"]
                if target.get("percentile") is not None:
                    parts.append(f"第 {target['percentile']} 百分位")
                for field, label in (("threshold_min", "下限"), ("threshold_max", "上限")):
                    if target.get(field) is not None:
                        parts.append(f"{label} {_vrt_number(target[field])} {unit}")
                details.append("，".join(parts))
            if ota and setup.get("target_field_v_m") is not None:
                details.append(f"测试区目标场强 {setup['target_field_v_m']} V/m（仅记录）")
            if setup.get("scenario_sha256"):
                details.append(f"场景内容摘要（SHA-256）：{setup['scenario_sha256']}")
            if asset.get("mock_only") or binding.get("mock_only"):
                details.append("本次绑定仅供模拟驱动使用。")
            if binding.get("execution_mode") == "simulated" and binding.get("simulated_device_project") is True:
                details.append("本次引用原设备工程进行模拟；未在仪器播放，吞吐为模拟值，不计入正式指标。")
                rehearsal = setup.get("simulated_calibration")
                if not ota and rehearsal:
                    details.append(f"模拟演练，非实测，不是校准证书。端口演练编号：{rehearsal['id']}")
                    details.append(f"演练摘要（SHA-256）：{rehearsal['sha256']}")
                    details.append("分段损耗仅作演练依据，不调整功率，不计入正式判定。")
                    for row in rehearsal["rows"]:
                        segment = "基站至仿真器输入" if row["segment"] == "tx" else "仿真器输出至终端"
                        origin = {"topology": "拓扑设定", "manual": "手填模拟值"}.get(row["source"], "来源未知")
                        details.append(f"{segment} {row['source_port']} → {row['target_port']}，"
                                       f"{row['cable_id']}，{origin}，演练损耗 {row['loss_db']} dB。")
            calibration = (binding.get("real_preflight") or {}).get("calibration") or {}
            if calibration.get("id"):
                details.append(f"本次执行的传导校准记录：{calibration['id']}")
                if calibration.get("evidence_sha256"):
                    details.append(f"校准原文摘要（SHA-256）：{calibration['evidence_sha256']}")
            simulated_reference = setup.get("calibration") or {}
            if not ota and simulated_reference.get("source") == "simulated_topology" and simulated_reference.get("mock_only") is True:
                details.append(f"逐端口模拟校准参考：{simulated_reference['frequency_mhz']} MHz，带宽 {simulated_reference['bandwidth_mhz']} MHz。线损取自本次接线设定，未实测，不用于正式判定。")
                for row in simulated_reference["ports"]:
                    tx_loss, rx_loss = row["tx_loss_db"], row["rx_loss_db"]
                    details.append(f"发 {row['tx']} → 输入 {row['input_port']}（{row['tx_cable']}，{tx_loss if tx_loss is not None else '未登记'} dB），输出 {row['output_port']} → 收 {row['rx']}（{row['rx_cable']}，{rx_loss if rx_loss is not None else '未登记'} dB）")
            if not ota:
                scope = calibration.get("scope") or {}
                if calibration:
                    details.append("校准核对通过" if calibration.get("applicable") is True else
                                   "校准未通过" if calibration.get("applicable") is False else "校准结果未知")
                    details.extend(calibration.get("reasons") or [])
                if scope:
                    for field, label, unit in (
                        ("center_frequency_hz", "中心频率", "Hz"), ("bandwidth_mhz", "带宽", "MHz"),
                        ("tx_power_dbm", "基站小区设定功率", "dBm"),
                        ("base_station_id", "基站", ""), ("channel_emulator_id", "信道仿真器", ""),
                        ("dut_id", "车载设备", ""),
                    ):
                        if scope.get(field) is not None:
                            details.append(f"本次申请的工作点 · {label} {scope[field]} {unit}".strip())
                if calibration.get("source_report_ids"):
                    for p in calibration.get("ports", []):
                        details.append(f"发 {p['tx']} → 收 {p['rx']}：{p.get('issuer') or '签发方未记录'}，{p.get('report_number') or '编号未记录'}，测量于 {p.get('measured_at') or '未记录'}，原件 {p.get('report_sha256') or '未记录'}")
                if not calibration.get("id"):
                    details.append("本次执行未记录现场逐端口校准。")
                plan = binding.get("receiver_power_plan") or {}
                for port in plan.get("predictions", []):
                    if port.get("frame") == plan.get("reference_frame") and port.get("target_dut_dbm") is not None:
                        details.append(f"源帧 {port['frame']}，接收插口 {port.get('physical_rx')} 的预测目标 "
                                       f"{port['target_dut_dbm']} dBm。")
            if asset.get("sha256"):
                details.append(f"资产摘要（SHA-256）：{asset['sha256']}")
            for link in asset.get("links", []):
                details.append(f"{link['file']}  SHA-256 {link['sha256']}")
            for path in setup.get("port_mapping", []):
                details.append(f"发射 {path['tx']} → 接收 {path['rx']}，"
                               f"仿真器输入端口 {path['input_port']}，输出端口 {path['output_port']}")
            elements.extend(Paragraph(escape(detail), self.styles["BodyText"]) for detail in details)
        for text in _vrt_observation_lines(data.get("observations", [])):
            elements.append(Paragraph(escape(text), self.styles["BodyText"]))

        kpi_summary = data.get('kpi_summary', [])
        if not kpi_summary:
            elements.append(Paragraph("没有可用于正式判定的测量指标。", self.styles['BodyText']))
            return elements

        # KPI summary table
        kpi_rows = [
            [Paragraph('<b>KPI Metric</b>', self.styles['BodyText']),
             Paragraph('<b>Mean</b>', self.styles['BodyText']),
             Paragraph('<b>Min</b>', self.styles['BodyText']),
             Paragraph('<b>Max</b>', self.styles['BodyText']),
             Paragraph('<b>Target</b>', self.styles['BodyText']),
             Paragraph('<b>Result</b>', self.styles['BodyText'])]
        ]

        for kpi in kpi_summary:
            name = kpi.get('name', 'Unknown')
            target = kpi.get('target')
            passed = kpi.get('passed', None)

            # Format result with color indicator
            if passed is True:
                result_text = '✓ PASS'
                result_color = colors.HexColor('#43a047')
            elif passed is False:
                result_text = '× FAIL'
                result_color = colors.HexColor('#e53935')
            else:
                result_text = '- N/A'
                result_color = colors.gray

            kpi_rows.append([
                Paragraph(name, self.styles['BodyText']),
                *(Paragraph(escape(_vrt_number(kpi.get(key), missing="缺测")), self.styles["BodyText"])
                  for key in ("mean", "min", "max")),
                Paragraph(escape(_vrt_number(target, missing="未设定")), self.styles['BodyText']),
                Paragraph(f'<font color="{result_color}">{result_text}</font>', self.styles['BodyText'])
            ])

        table = Table(kpi_rows, colWidths=[100, 70, 70, 70, 70, 70])
        table.setStyle(TableStyle([
            ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1565c0')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTSIZE', (0, 0), (-1, -1), 9),
            ('PADDING', (0, 0), (-1, -1), 5),
            ('ALIGN', (1, 1), (-1, -1), 'CENTER'),
        ]))
        elements.append(table)

        # Overall pass rate
        overall_result = data.get('overall_result', 'incomplete')
        # 可能为 None（没有可信判决时）—— 直接插进 f-string 会印出 "None%"
        pass_rate = data.get('pass_rate')
        elements.append(Spacer(1, 12))

        result_color = '#43a047' if overall_result == 'passed' else '#e53935' if overall_result == 'failed' else '#ff9800'
        # ⚠️ 三元表达式**不能**直接跨相邻 f-string 写（外审 P2）：
        #    Python 先把相邻字符串拼起来再套三元，于是 false 分支只剩
        #    "(Pass Rate: 100.0%)"，整句 "Overall Result: ..." 被静默吃掉。
        #    把判断收进一个变量，字符串拼接保持完整。
        _rate_txt = "未判定" if pass_rate is None else f"{pass_rate}%"
        elements.append(Paragraph(
            f'<b>Overall Result:</b> <font color="{result_color}">{overall_result.upper()}</font> '
            f'(Pass Rate: {_rate_txt})',
            self.styles['BodyText']
        ))

        return elements

    def _generate_vrt_phases_section(self, data: Dict[str, Any]) -> List:
        """Generate VRT phases/stages results section"""
        elements = []

        phases = data.get('phases', [])
        if not phases:
            elements.append(Paragraph("<i>No phase data available</i>", self.styles['BodyText']))
            return elements

        # Phases table
        phase_rows = [
            [Paragraph('<b>Phase</b>', self.styles['BodyText']),
             Paragraph('<b>Duration</b>', self.styles['BodyText']),
             Paragraph('<b>Status</b>', self.styles['BodyText']),
             Paragraph('<b>Pass Rate</b>', self.styles['BodyText']),
             Paragraph('<b>Notes</b>', self.styles['BodyText'])]
        ]

        for phase in phases:
            name = phase.get('name') or phase.get('phase_name') or 'Unknown'
            duration = phase.get('duration_s') or phase.get('duration') or 0
            status = phase.get('status') or phase.get('result') or 'unknown'
            pass_rate = phase.get('pass_rate', 100 if status == 'passed' else 0)
            notes = phase.get('notes') or phase.get('description') or ''

            # Color based on status
            if status in ['passed', 'pass', 'success']:
                status_text = f'<font color="#43a047">✓ {status}</font>'
            elif status in ['failed', 'fail', 'error']:
                status_text = f'<font color="#e53935">× {status}</font>'
            else:
                status_text = str(status)

            # Safely handle notes that might be None
            notes_str = str(notes) if notes else ''
            notes_display = notes_str[:50] + '...' if len(notes_str) > 50 else notes_str

            phase_rows.append([
                Paragraph(str(name), self.styles['BodyText']),
                Paragraph(f'{duration:.1f}s' if isinstance(duration, (int, float)) else str(duration), self.styles['BodyText']),
                Paragraph(status_text, self.styles['BodyText']),
                Paragraph("未判定" if pass_rate is None else f'{pass_rate}%',
                          self.styles['BodyText']),
                Paragraph(notes_display, self.styles['BodyText'])
            ])

        table = Table(phase_rows, colWidths=[100, 70, 80, 70, 130])
        table.setStyle(TableStyle([
            ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1565c0')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTSIZE', (0, 0), (-1, -1), 9),
            ('PADDING', (0, 0), (-1, -1), 5),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ]))
        elements.append(table)

        return elements

    def _generate_vrt_trajectory_section(self, data: Dict[str, Any]) -> List:
        """Generate VRT trajectory visualization section"""
        elements = []

        trajectory = data.get('trajectory', [])
        if not trajectory:
            elements.append(Paragraph("<i>No trajectory data available</i>", self.styles['BodyText']))
            return elements

        # Summary statistics
        if trajectory:
            total_points = len(trajectory)
            start_point = trajectory[0] if trajectory else {}
            end_point = trajectory[-1] if trajectory else {}

            elements.append(Paragraph(
                f'<b>Trajectory Summary:</b> {total_points} data points recorded',
                self.styles['BodyText']
            ))
            elements.append(Spacer(1, 6))

            for label, point in (("首个轨迹点", start_point), ("最后轨迹点", end_point)):
                elements.append(Paragraph(escape(f"{label}：{_vrt_coordinates(point)}"), self.styles['BodyText']))

        # Note about visualization
        elements.append(Spacer(1, 12))
        elements.append(Paragraph(
            '<i>Note: Interactive trajectory map is available in the web interface.</i>',
            self.styles['BodyText']
        ))

        return elements

    def _generate_vrt_network_config_section(self, data: Dict[str, Any]) -> List:
        """Generate VRT network configuration section"""
        elements = []

        network = data.get('network', data.get('network_config_detail', {}))
        if not network:
            elements.append(Paragraph("<i>No network configuration available</i>", self.styles['BodyText']))
            return elements

        # Network config table
        config_rows = [
            [Paragraph('<b>Parameter</b>', self.styles['BodyText']),
             Paragraph('<b>Value</b>', self.styles['BodyText'])]
        ]

        # Extract common network parameters
        network_params = {
            'Technology': network.get('technology', network.get('rat', 'N/A')),
            'Frequency Band': network.get('frequency_band', network.get('band', 'N/A')),
            'Bandwidth': network.get('bandwidth', 'N/A'),
            'Duplex Mode': network.get('duplex_mode', 'N/A'),
            'MIMO Config': network.get('mimo_config', network.get('antenna_config', 'N/A')),
            'Channel Model': network.get('channel_model', 'N/A'),
        }

        for param, value in network_params.items():
            if value and value != 'N/A':
                config_rows.append([
                    Paragraph(param, self.styles['BodyText']),
                    Paragraph(str(value), self.styles['BodyText'])
                ])

        if len(config_rows) > 1:
            table = Table(config_rows, colWidths=[150, 300])
            table.setStyle(TableStyle([
                ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1565c0')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('BACKGROUND', (0, 1), (0, -1), colors.whitesmoke),
                ('FONTSIZE', (0, 0), (-1, -1), 10),
                ('PADDING', (0, 0), (-1, -1), 6),
            ]))
            elements.append(table)

        # Base station info if available
        base_stations = data.get('base_stations', [])
        if base_stations:
            elements.append(Spacer(1, 12))
            elements.append(Paragraph(f'<b>Base Stations:</b> {len(base_stations)} configured', self.styles['BodyText']))

        return elements

    def _generate_vrt_events_section(self, data: Dict[str, Any]) -> List:
        """Generate VRT events and handovers section"""
        elements = []
        if data.get("mode") == "digital_twin":
            timeline = data.get("simulation_timeline") or {}
            notes = timeline.get("events") or []
            names = {"handover": "切换", "beam_switch": "波束切换",
                     "traffic_burst": "突发业务", "rf_impairment": "射频损伤"}
            states = {"triggered": "已触发", "pending": "未触发", "out_of_route": "路线范围外"}
            elements.append(Paragraph("数字孪生时间线注记（非实测网络事件，不计入切换成功率）",
                                      self.styles["SubsectionTitle"]))
            if not notes:
                elements.append(Paragraph("本次时间线未记录注记。", self.styles["BodyText"]))
            # 时间线在冻结时已按触发时刻排序；状态以本次执行的截止位置为准。
            for outside in (False, True):
                group = [note for note in notes if (note.get("status") == "out_of_route") == outside]
                if outside and group:
                    elements.append(Paragraph("路线范围外的注记", self.styles["SubsectionTitle"]))
                for note in group:
                    name = names.get(note.get("event_type"), "场景事件")
                    description = note.get("description")
                    if description:
                        name += f"：{description}"
                    text = (f"{_vrt_number(note.get('trigger_time_s'))} 秒 · {note.get('origin_label') or '来源未核验'}"
                            f" · {states.get(note.get('status'), '状态未知')} · {name}")
                    elements.append(Paragraph(escape(text), self.styles["BodyText"]))

        events = data.get('events', [])
        elements.append(Paragraph("网络事件记录", self.styles["SubsectionTitle"]))
        if not events:
            elements.append(Paragraph("没有已核验的实测网络事件。", self.styles['BodyText']))
            return elements

        # Events table
        event_rows = [
            [Paragraph('<b>Time</b>', self.styles['BodyText']),
             Paragraph('<b>Event Type</b>', self.styles['BodyText']),
             Paragraph('<b>Details</b>', self.styles['BodyText'])]
        ]

        for event in events[:50]:  # Limit to first 50 events
            time_s = event.get('time_s', event.get('timestamp', 0))
            event_type = event.get('type', event.get('event_type', 'Unknown'))
            details = event.get('details', event.get('description', event.get('message', '')))

            # Format time
            time_str = f'{time_s:.1f}s' if isinstance(time_s, (int, float)) else str(time_s)

            event_rows.append([
                Paragraph(time_str, self.styles['BodyText']),
                Paragraph(event_type, self.styles['BodyText']),
                Paragraph(details[:80] + '...' if len(str(details)) > 80 else str(details), self.styles['BodyText'])
            ])

        table = Table(event_rows, colWidths=[60, 100, 290])
        table.setStyle(TableStyle([
            ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1565c0')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTSIZE', (0, 0), (-1, -1), 9),
            ('PADDING', (0, 0), (-1, -1), 4),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ]))
        elements.append(table)

        if len(events) > 50:
            elements.append(Spacer(1, 6))
            elements.append(Paragraph(
                f'<i>Showing first 50 of {len(events)} events. Full log available in execution details.</i>',
                self.styles['BodyText']
            ))

        return elements

    # ==================== Calibration Report Section Generators ====================

    def _generate_calibration_probe_section(self, data: Dict[str, Any]) -> List:
        """Generate probe calibration summary section"""
        elements = []

        probe_cal = data.get('probe_calibration', {})
        if not probe_cal:
            elements.append(Paragraph("<i>No probe calibration data available</i>", self.styles['BodyText']))
            return elements

        chamber = data.get('probe_chamber') or data.get('chamber')
        if chamber:
            elements.append(Paragraph(
                '<b>Chamber:</b> '
                f'{escape(str(chamber.get("name", "Unknown")))} '
                f'({escape(str(chamber.get("id", "Unknown")))})',
                self.styles['BodyText'],
            ))
            elements.append(Spacer(1, 8))

        # Probe summary statistics
        probe_summary = data.get('probe_summary', {})
        if probe_summary:
            elements.append(Paragraph('<b>Probe Calibration Overview</b>', self.styles['SubsectionTitle']))
            elements.append(Spacer(1, 8))

            pass_rate = probe_summary.get('pass_rate')
            pass_rate_text = (
                f"{pass_rate:.1f}%" if pass_rate is not None else '未判定'
            )
            summary_data = [
                ['Metric', 'Value'],
                ['Total Calibrations', str(probe_summary.get('total_executions', 0))],
                ['Passed', Paragraph(f'<font color="green">{probe_summary.get("passed", 0)}</font>', self.styles['BodyText'])],
                ['Failed', Paragraph(f'<font color="red">{probe_summary.get("failed", 0)}</font>', self.styles['BodyText'])],
                ['Undetermined', str(probe_summary.get('undetermined', 0))],
                ['Pass Rate', pass_rate_text],
            ]

            table = Table(summary_data, colWidths=[150, 150])
            table.setStyle(TableStyle([
                ('FONTNAME', (0, 0), (-1, -1), self.font_name),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#4caf50')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTSIZE', (0, 0), (-1, -1), 10),
                ('PADDING', (0, 0), (-1, -1), 6),
            ]))
            elements.append(table)
            elements.append(Spacer(1, 15))

        # Calibration type breakdown
        def verdict_cell(verdict):
            if verdict is True:
                status, color = '✓ PASS', '#43a047'
            elif verdict is False:
                status, color = '× FAIL', '#e53935'
            else:
                status, color = '? UNVERIFIED', '#f9a825'
            return Paragraph(
                f'<font color="{color}">{status}</font>',
                self.styles['BodyText'],
            )

        cal_types = [
            ('amplitude', 'Amplitude Calibration', '探头 TX/RX 增益校准'),
            ('phase', 'Phase Calibration', '相位偏差和群时延校准'),
            ('polarization', 'Polarization Calibration', 'XPD 和轴比校准'),
            ('pattern', 'Pattern Calibration', '3D 辐射方向图校准'),
            ('link', 'Link Calibration', '端到端链路验证'),
            ('path_loss', 'Path Loss Calibration', '路损校准（来源必须可审计）'),
            ('rf_chain', 'RF Chain Calibration', 'LNA / PA / 双工器链路校准'),
            ('multi_freq_path_loss', 'Multi-Frequency Path Loss', '探头宽带扫频路损校准'),
        ]

        for cal_type, title, description in cal_types:
            cal_data = probe_cal.get(cal_type, [])
            if cal_data:
                elements.append(Paragraph(f'<b>{title}</b>', self.styles['SubsectionTitle']))
                elements.append(Paragraph(f'<i>{description}</i>', self.styles['BodyText']))
                elements.append(Spacer(1, 6))

                # Create table for this calibration type
                if cal_type == 'path_loss':
                    headers = ['Frequency (MHz)', 'Probes', 'Provenance', 'Status', 'Calibrated At']
                    rows = [headers]
                    warning_rows = [['Calibration', 'Warnings']]
                    for cal in cal_data[:20]:
                        verdict = cal.get('validation_pass')
                        provenance = str(cal.get('provenance', 'unknown')).upper()
                        rows.append([
                            str(cal.get('frequency_mhz', '-')),
                            str(cal.get('num_probes', '-')),
                            provenance,
                            verdict_cell(verdict),
                            str(cal.get('calibrated_at', '-'))[:19],
                        ])
                        warnings = cal.get('warnings')
                        if warnings is None:
                            warning_text = '? NOT RECORDED (legacy certificate)'
                        elif warnings:
                            warning_text = '<br/>'.join(
                                escape(str(warning)) for warning in warnings
                            )
                        else:
                            warning_text = 'None'
                        warning_rows.append([
                            Paragraph(
                                escape(
                                    f"{cal.get('frequency_mhz', '-')} MHz / "
                                    f"{str(cal.get('calibrated_at', '-'))[:19]}"
                                ),
                                self.styles['BodyText'],
                            ),
                            Paragraph(warning_text, self.styles['BodyText']),
                        ])
                elif cal_type == 'amplitude':
                    headers = ['Probe ID', 'Polarization', 'Status', 'Calibrated At']
                    rows = [headers]
                    for cal in cal_data[:20]:  # Limit to 20 entries
                        rows.append([
                            str(cal.get('probe_id', '-')),
                            cal.get('polarization', '-'),
                            verdict_cell(cal.get('validation_pass')),
                            str(cal.get('calibrated_at', '-'))[:19],
                        ])
                elif cal_type == 'phase':
                    headers = ['Probe ID', 'Ref Probe', 'Status', 'Calibrated At']
                    rows = [headers]
                    for cal in cal_data[:20]:
                        rows.append([
                            str(cal.get('probe_id', '-')),
                            str(cal.get('reference_probe_id', '-')),
                            verdict_cell(cal.get('validation_pass')),
                            str(cal.get('calibrated_at', '-'))[:19],
                        ])
                elif cal_type == 'pattern':
                    headers = [
                        'Probe ID', 'Source', 'Frozen Route',
                        'Formal Eligibility', 'Measured At',
                    ]
                    rows = [headers]
                    warning_rows = [['Calibration', 'Warnings']]
                    for cal in cal_data[:20]:
                        route_text = (
                            f"{cal.get('topology_id') or '-'} / "
                            f"{cal.get('chain_id') or '-'} / "
                            f"{cal.get('ce_port') or '-'}"
                        )
                        eligible = cal.get('formal_eligible') is True
                        reasons = cal.get('eligibility_reasons') or []
                        eligibility_text = (
                            'FORMAL'
                            if eligible
                            else 'UNVERIFIED: ' + ', '.join(
                                escape(str(reason)) for reason in reasons
                            )
                        )
                        rows.append([
                            str(cal.get('probe_id', '-')),
                            escape(str(cal.get('source', 'unknown'))),
                            Paragraph(escape(route_text), self.styles['BodyText']),
                            Paragraph(eligibility_text, self.styles['BodyText']),
                            str(cal.get('calibrated_at', '-'))[:19],
                        ])
                        warnings = cal.get('warnings')
                        warning_text = (
                            '? NOT RECORDED (legacy certificate)'
                            if warnings is None
                            else '<br/>'.join(escape(str(item)) for item in warnings)
                            if warnings else 'None'
                        )
                        warning_rows.append([
                            Paragraph(escape(f"Probe {cal.get('probe_id', '-')}"),
                                      self.styles['BodyText']),
                            Paragraph(warning_text, self.styles['BodyText']),
                        ])
                elif cal_type == 'rf_chain':
                    headers = ['Chain', 'Frequency (MHz)', 'Status', 'Calibrated At']
                    rows = [headers]
                    for cal in cal_data[:20]:
                        rows.append([
                            str(cal.get('chain_type', '-')),
                            str(cal.get('frequency_mhz', '-')),
                            verdict_cell(cal.get('validation_pass')),
                            str(cal.get('calibrated_at', '-'))[:19],
                        ])
                elif cal_type == 'multi_freq_path_loss':
                    headers = [
                        'Probe ID', 'Frequency Range (MHz)', 'Provenance',
                        'Status', 'Calibrated At',
                    ]
                    rows = [headers]
                    warning_rows = [['Calibration', 'Warnings']]
                    for cal in cal_data[:20]:
                        rows.append([
                            str(cal.get('probe_id', '-')),
                            f"{cal.get('freq_start_mhz', '-')} - {cal.get('freq_stop_mhz', '-')}",
                            str(cal.get('provenance', 'unknown')).upper(),
                            verdict_cell(cal.get('validation_pass')),
                            str(cal.get('calibrated_at', '-'))[:19],
                        ])
                        warnings = cal.get('warnings')
                        if warnings is None:
                            warning_text = '? NOT RECORDED (legacy certificate)'
                        elif warnings:
                            warning_text = '<br/>'.join(
                                escape(str(warning)) for warning in warnings
                            )
                        else:
                            warning_text = 'None'
                        warning_rows.append([
                            Paragraph(
                                escape(
                                    f"Probe {cal.get('probe_id', '-')} / "
                                    f"{cal.get('freq_start_mhz', '-')} - "
                                    f"{cal.get('freq_stop_mhz', '-')} MHz / "
                                    f"{str(cal.get('calibrated_at', '-'))[:19]}"
                                ),
                                self.styles['BodyText'],
                            ),
                            Paragraph(warning_text, self.styles['BodyText']),
                        ])
                else:
                    headers = ['Probe ID', 'Status', 'Calibrated At']
                    rows = [headers]
                    for cal in cal_data[:20]:
                        rows.append([
                            str(cal.get('probe_id', '-')),
                            verdict_cell(cal.get('validation_pass')),
                            str(cal.get('calibrated_at', '-'))[:19],
                        ])

                if len(rows) > 1:
                    table = Table(rows, repeatRows=1)
                    table.setStyle(TableStyle([
                        ('FONTNAME', (0, 0), (-1, -1), self.font_name),
                        ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
                        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#81c784')),
                        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                        ('FONTSIZE', (0, 0), (-1, -1), 9),
                        ('PADDING', (0, 0), (-1, -1), 4),
                    ]))
                    elements.append(table)

                    if cal_type in ('path_loss', 'multi_freq_path_loss', 'pattern'):
                        elements.append(Spacer(1, 6))
                        elements.append(Paragraph(
                            (
                                '<b>Path Loss Warning Audit</b>'
                                if cal_type == 'path_loss'
                                else '<b>Pattern Warning Audit</b>'
                                if cal_type == 'pattern'
                                else '<b>Multi-Frequency Warning Audit</b>'
                            ),
                            self.styles['BodyText'],
                        ))
                        warning_table = Table(
                            warning_rows,
                            colWidths=[150, 300],
                            repeatRows=1,
                        )
                        warning_table.setStyle(TableStyle([
                            ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
                            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#fff3e0')),
                            ('FONTSIZE', (0, 0), (-1, -1), 8),
                            ('PADDING', (0, 0), (-1, -1), 4),
                            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                        ]))
                        elements.append(warning_table)

                if len(cal_data) > 20:
                    elements.append(Paragraph(
                        f'<i>Showing 20 of {len(cal_data)} calibrations</i>',
                        self.styles['BodyText']
                    ))

                elements.append(Spacer(1, 12))

        return elements

    def _generate_calibration_channel_section(self, data: Dict[str, Any]) -> List:
        """Generate channel calibration summary section"""
        elements = []

        channel_cal = data.get('channel_calibration', {})
        if not channel_cal:
            elements.append(Paragraph("<i>No channel calibration data available</i>", self.styles['BodyText']))
            return elements

        # Channel summary statistics
        channel_summary = data.get('channel_summary', {})
        if channel_summary:
            elements.append(Paragraph('<b>Channel Calibration Overview</b>', self.styles['SubsectionTitle']))
            elements.append(Spacer(1, 8))

            pass_rate = channel_summary.get('pass_rate')
            summary_data = [
                ['Metric', 'Value'],
                ['Total Calibrations', str(channel_summary.get('total_executions', 0))],
                ['Passed', Paragraph(f'<font color="green">{channel_summary.get("passed", 0)}</font>', self.styles['BodyText'])],
                ['Failed', Paragraph(f'<font color="red">{channel_summary.get("failed", 0)}</font>', self.styles['BodyText'])],
                ['Pass Rate', 'N/A' if pass_rate is None else f"{pass_rate:.1f}%"],
            ]

            table = Table(summary_data, colWidths=[150, 150])
            table.setStyle(TableStyle([
                ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1976d2')),
                ('FONTNAME', (0, 0), (-1, -1), self.font_name),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTSIZE', (0, 0), (-1, -1), 10),
                ('PADDING', (0, 0), (-1, -1), 6),
            ]))
            elements.append(table)
            elements.append(Spacer(1, 15))

        # Calibration type breakdown
        cal_types = [
            ('temporal', '时域诊断（非标准 PDP）', '代理或未验证方法，不提供正式判词'),
            ('doppler', '多普勒诊断', '未验证方法，仅供诊断，不提供正式判词'),
            ('spatial_correlation', '空间相关性诊断', '模拟工程统计，不提供正式判词'),
            ('angular_spread', '角度扩展诊断', '模拟工程统计，不提供正式判词'),
            ('quiet_zone', 'Quiet Zone Calibration', '静区场均匀性验证'),
            ('eis', 'EIS诊断', '模拟工程统计，不提供正式判词'),
        ]

        for cal_type, title, description in cal_types:
            cal_data = channel_cal.get(cal_type, [])
            if cal_data:
                elements.append(Paragraph(f'<b>{title}</b>', self.styles['SubsectionTitle']))
                elements.append(Paragraph(f'<i>{description}</i>', self.styles['BodyText']))
                elements.append(Spacer(1, 6))

                # Create table for this calibration type
                if cal_type == 'temporal':
                    headers = ['Scenario', 'Condition', 'Freq (GHz)', 'RMS Delay Error', 'Status']
                    rows = [headers]
                    for cal in cal_data[:15]:
                        status = 'UNKNOWN / diagnostic only'
                        status_color = '#757575'
                        error = None
                        rows.append([
                            cal.get('scenario_type', '-'),
                            cal.get('scenario_condition', '-'),
                            str(cal.get('fc_ghz', '-')),
                            f"{error:.1f}%" if error else '-',
                            Paragraph(f'<font color="{status_color}">{status}</font>', self.styles['BodyText']),
                        ])
                elif cal_type in ('doppler', 'spatial_correlation', 'angular_spread', 'eis'):
                    rows = [['Record', 'Freq (GHz)', 'Status']]
                    for cal in cal_data[:15]:
                        rows.append([
                            str(cal.get('id', '-')),
                            str(cal.get('fc_ghz', '-')),
                            Paragraph('UNKNOWN / diagnostic only', self.styles['BodyText']),
                        ])
                elif cal_type == 'quiet_zone':
                    headers = ['Shape', 'Diameter (m)', 'Amp Uniform (dB)', 'Phase Uniform (°)', 'Status']
                    rows = [headers]
                    for cal in cal_data[:15]:
                        verdict = cal.get('validation_pass')
                        if verdict is True:
                            status, status_color = '✓ PASS', '#43a047'
                        elif verdict is False:
                            status, status_color = '× FAIL', '#e53935'
                        else:
                            status, status_color = 'UNKNOWN', '#f9a825'
                        amplitude = cal.get('amplitude_uniformity_db')
                        phase = cal.get('phase_uniformity_deg')
                        rows.append([
                            cal.get('quiet_zone_shape', '-'),
                            str(cal.get('quiet_zone_diameter_m', '-')),
                            f"±{amplitude:.2f}" if amplitude is not None else 'N/A',
                            f"±{phase:.1f}" if phase is not None else 'N/A',
                            Paragraph(f'<font color="{status_color}">{status}</font>', self.styles['BodyText']),
                        ])
                else:
                    continue

                if len(rows) > 1:
                    table = Table(rows, repeatRows=1)
                    table.setStyle(TableStyle([
                        ('GRID', (0, 0), (-1, -1), 0.5, colors.lightgrey),
                        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#64b5f6')),
                        ('FONTNAME', (0, 0), (-1, -1), self.font_name),
                        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                        ('FONTSIZE', (0, 0), (-1, -1), 9),
                        ('PADDING', (0, 0), (-1, -1), 4),
                    ]))
                    elements.append(table)

                if len(cal_data) > 15:
                    elements.append(Paragraph(
                        f'<i>Showing 15 of {len(cal_data)} calibrations</i>',
                        self.styles['BodyText']
                    ))

                elements.append(Spacer(1, 12))

        return elements
