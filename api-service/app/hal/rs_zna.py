"""
R&S ZNA Vector Network Analyzer Driver
=======================================

Real HAL Driver for Rohde & Schwarz ZNA series VNAs.
ZNA shares the same SCPI command set as ZNB with extensions.

Reference: R&S ZNA User Manual, SCPI Command Reference.
"""

import logging
import asyncio
from typing import Dict, Any, List
from datetime import datetime
import numpy as np

from app.hal.base import (
    InstrumentStatus,
    InstrumentCapability,
    InstrumentMetrics,
    resolve_configured_instrument_host,
)
from app.hal.vna import VNADriver

logger = logging.getLogger(__name__)


class ZnaScpi:
    """R&S ZNA SCPI command set"""
    IDN = "*IDN?"
    RST = "*RST"
    OPC = "*OPC?"
    ERR = "SYST:ERR?"

    # Channel & Sweep
    SET_POINTS = "SENSe1:SWEep:POINts {points}"
    SET_START_FREQ = "SENSe1:FREQuency:STARt {freq}"
    SET_STOP_FREQ = "SENSe1:FREQuency:STOP {freq}"
    SET_CENTER_FREQ = "SENSe1:FREQuency:CENTer {freq}"
    SET_SPAN = "SENSe1:FREQuency:SPAN {span}"
    SET_IFBW = "SENSe1:BANDwidth:RESolution {bw}"

    # Trace / Measurement
    DEF_MEAS = "CALCulate1:PARameter:SDEFine 'Trc1', '{param}'"
    SEL_TRACE = "CALCulate1:PARameter:SELect 'Trc1'"
    DATA_FMT = "FORMat:DATA ASCii"

    # Trigger / Sweep control
    INIT_CONT_OFF = "INITiate1:CONTinuous OFF"
    INIT_IMM = "INITiate1:IMMediate; *OPC?"
    SWEEP_SINGLE = "SENSe1:SWEep:MODE SINGle"

    # Data readout
    READ_SDATA = "CALCulate1:DATA? SDATa"       # Complex S-data pairs
    READ_FDATA = "CALCulate1:DATA? FDATa"       # Formatted data

    # Power / Port
    SET_SOURCE_POWER = "SOURce1:POWer1 {power}"  # dBm

    # Calibration
    CORR_AUTO = "SENSe1:CORRection:COLLect:METHod:DEFine"

    # Display
    DISP_UPD_ON = "SYSTem:DISPlay:UPDate ON"
    DISP_UPD_OFF = "SYSTem:DISPlay:UPDate OFF"


class RealRsZnaDriver(VNADriver):
    """
    Real HAL Driver for R&S ZNA Vector Network Analyzer

    Supports:
    - S-parameter measurement (S11, S21, S12, S22, multiport)
    - Frequency sweep configuration
    - Complex data readout (magnitude + phase)
    - SCPI trace logging via HAL base class

    三层架构: InstrumentDriver → VNADriver → RealRsZnaDriver
    """

    def __init__(self, instrument_id: str, config: Dict[str, Any]):
        super().__init__(instrument_id, config)
        self._reject_incompatible_visa_resource(allowed_type="SOCKET")
        self.ip_address: str = self._connection_host
        self.port: int = self._resolved_tcp_port(5025)
        self._connection_visa_resource = self._resolved_visa_resource(
            f"TCPIP::{self.ip_address}::{self.port}::SOCKET",
            socket_prefix="TCPIP",
        )
        self._visa_rm = None
        self._visa_session = None

    async def connect(self) -> bool:
        if self._connection_config_error or not self.ip_address:
            return self._fail_missing_connection_address()
        self._set_status(InstrumentStatus.CONNECTING)
        try:
            import pyvisa
            self._visa_rm = pyvisa.ResourceManager("@py")
            resource_string = self._connection_visa_resource
            self._visa_session = self._visa_rm.open_resource(
                resource_string, timeout=15000
            )
            # R&S instruments over raw socket need read/write terminators
            self._visa_session.read_termination = "\n"
            self._visa_session.write_termination = "\n"

            idn = self._query(ZnaScpi.IDN).strip()
            logger.info(f"[ZNA] Connected to {idn}")

            # Initialize for automation
            self._write(ZnaScpi.DATA_FMT)
            self._write(ZnaScpi.DISP_UPD_OFF)   # Speed up remote operation
            self._write(ZnaScpi.INIT_CONT_OFF)   # Single sweep mode

            self._set_status(InstrumentStatus.CONNECTED)
            return True
        except Exception as e:
            logger.error(f"[ZNA] Connection failed ({self.ip_address}:{self.port}): {e}")
            self._set_status(InstrumentStatus.ERROR, str(e))
            return False

    async def disconnect(self) -> bool:
        try:
            if self._visa_session:
                self._write(ZnaScpi.DISP_UPD_ON)  # Restore display
                self._visa_session.close()
                self._visa_session = None
            # ⚠ **不调** `self._visa_rm.close()`: RM 是**进程级共享单例**, 关它会连带
            # 关掉其它仪表的会话 (权威说明见 `app/hal/_visa_reconnect.py` 的
            # 「ResourceManager 所有权」一节)。自己的 session 上面已经关了, 这里只丢引用。
            self._visa_rm = None
            self._set_status(InstrumentStatus.DISCONNECTED)
            return True
        except Exception as e:
            logger.error(f"[ZNA] Disconnect error: {e}")
            return False

    async def configure(self, config: Dict[str, Any]) -> bool:
        """Apply runtime configuration"""
        try:
            if "source_power_dbm" in config:
                self._write(ZnaScpi.SET_SOURCE_POWER.format(power=config["source_power_dbm"]))
            if "if_bandwidth_hz" in config:
                self._write(ZnaScpi.SET_IFBW.format(bw=config["if_bandwidth_hz"]))
            self._query(ZnaScpi.OPC)
            return True
        except Exception as e:
            logger.error(f"[ZNA] Configure failed: {e}")
            return False

    async def setup_sweep(
        self, start_freq_hz: float, stop_freq_hz: float, points: int
    ) -> bool:
        """Configure frequency sweep range and resolution"""
        try:
            self._write(ZnaScpi.SET_START_FREQ.format(freq=start_freq_hz))
            self._write(ZnaScpi.SET_STOP_FREQ.format(freq=stop_freq_hz))
            self._write(ZnaScpi.SET_POINTS.format(points=points))
            self._query(ZnaScpi.OPC)
            logger.info(
                f"[ZNA] Sweep: {start_freq_hz/1e9:.3f}-{stop_freq_hz/1e9:.3f} GHz, "
                f"{points} points"
            )
            return True
        except Exception as e:
            logger.error(f"[ZNA] Setup sweep failed: {e}")
            return False

    async def measure_s_param(self, measurement: str = "S21") -> bool:
        """
        Define and trigger an S-parameter measurement.

        Args:
            measurement: S-parameter name, e.g. 'S11', 'S21', 'S22'
        """
        try:
            self._set_status(InstrumentStatus.BUSY)
            self._write(ZnaScpi.DEF_MEAS.format(param=measurement))
            self._write(ZnaScpi.SEL_TRACE)
            self._write(ZnaScpi.SWEEP_SINGLE)

            # Trigger single sweep and wait for completion
            self._query(ZnaScpi.INIT_IMM)

            self._set_status(InstrumentStatus.READY)
            logger.info(f"[ZNA] {measurement} measurement complete")
            return True
        except Exception as e:
            logger.error(f"[ZNA] Measure {measurement} failed: {e}")
            self._set_status(InstrumentStatus.ERROR, str(e))
            return False

    async def get_trace_data(self) -> List[complex]:
        """
        Read complex S-parameter data from active trace.

        Returns:
            List of complex values (Real + jImag) per frequency point
        """
        try:
            data_str = self._query(ZnaScpi.READ_SDATA)
            values = list(map(float, data_str.strip().split(",")))
            # R&S returns Real, Imag, Real, Imag...
            real_parts = values[0::2]
            imag_parts = values[1::2]
            complex_trace = [complex(r, i) for r, i in zip(real_parts, imag_parts)]
            logger.info(f"[ZNA] Read {len(complex_trace)} complex data points")
            return complex_trace
        except Exception as e:
            logger.error(f"[ZNA] Get trace data failed: {e}")
            return []

    def capture_prepared_s21(self, cancelled, *, expected_model=None):
        """在持有仪器租约的工作线程中采集；其他入口仍沿用原有驱动方法。"""
        from app.hal.zna_s21_capture import capture_s21, SweepStopUnknown
        if self._visa_session is None:
            raise SweepStopUnknown("网络分析仪尚未连接，请在目标仪器面板确认停发并核对仪器资源")
        transport_failure = None

        def query(command):
            nonlocal transport_failure
            if transport_failure is not None:
                raise IOError("上一次查询失败，无法把后续应答归到正确的命令")
            try:
                return self._query(command)
            except Exception as exc:
                transport_failure = exc
                raise

        try:
            return capture_s21(query, self._write, cancelled, expected_model=expected_model)
        finally:
            if transport_failure is not None:
                # 禁止下一次采集读到本次迟到的应答。仅关闭自己的 VISA 会话。
                session, self._visa_session = self._visa_session, None
                self._set_status(InstrumentStatus.ERROR, str(transport_failure))
                try:
                    session.close()
                finally:
                    raise SweepStopUnknown("网络分析仪应答中断，请在面板核对停发，并在仪器资源页重新连接") from transport_failure

    async def get_capabilities(self) -> list[InstrumentCapability]:
        return [
            InstrumentCapability(
                name="s_parameters",
                description="Full S-parameter measurement (S11, S21, S12, S22, multiport)",
                supported=True,
                parameters={
                    "ports": 4,
                    "frequency_range_ghz": [0.01, 67],
                },
            ),
            InstrumentCapability(
                name="time_domain",
                description="Time domain analysis (TDR/TDT)",
                supported=True,
                parameters={},
            ),
        ]

    async def get_metrics(self) -> InstrumentMetrics:
        return InstrumentMetrics(
            timestamp=datetime.utcnow(),
            metrics={
                "status": self.status.value,
            },
        )

    async def reset(self) -> bool:
        try:
            self._write(ZnaScpi.RST)
            self._query(ZnaScpi.OPC)
            self._write(ZnaScpi.DATA_FMT)
            logger.info("[ZNA] Reset to default state")
            return True
        except Exception as e:
            logger.error(f"[ZNA] Reset failed: {e}")
            return False

    # ===================================================================
    # 内部 VISA 工具方法 (SCPI 日志由基类 _write/_query 自动处理)
    # ===================================================================

    def _do_write(self, cmd: str) -> None:
        """发送 SCPI 写命令（由基类 _write() 自动调用）"""
        if not self._visa_session:
            raise ConnectionError("[ZNA] Not connected")
        self._visa_session.write(cmd)

    def _do_query(self, cmd: str) -> str:
        """发送 SCPI 查询并返回响应（由基类 _query() 自动调用）"""
        if not self._visa_session:
            raise ConnectionError("[ZNA] Not connected")
        return self._visa_session.query(cmd)
