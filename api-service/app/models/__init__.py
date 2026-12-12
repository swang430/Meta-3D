"""Database models"""
from app.models.vrt_port_calibration import VrtPortCalibration
from app.models.vrt_conducted_rehearsal import VrtConductedRehearsal
from app.models.diagnostic_run import DiagnosticRun  # 新采用记录的采集外键目标也须注册。
from app.models.vna_sweep import VnaSweep
from app.models.emquest_calibration import (
    EmquestOutputImport,
    EmquestRouteReview,
    EmquestRouteAdoption,
    EmquestRouteSelection,
    EmquestRouteRevocation,
)
from app.models.external_source_calibration import ExternalSourceCalibrationSession
from app.models.route_calibration import RouteCalibrationApplication, RouteCalibrationSelection, RouteCalibrationRevocation
from app.models.calibration import (
    SystemTRPCalibration,
    SystemTISCalibration,
    RepeatabilityTest,
    ComparabilityTest,
    CalibrationCertificate,
    QuietZoneCalibration,
)
from app.models.probe_calibration import (
    ProbeAmplitudeCalibration,
    ProbePhaseCalibration,
    ProbePolarizationCalibration,
    ProbePattern,
    LinkCalibration,
    ProbeCalibrationValidity,
    CalibrationStatus,
    Polarization,
    ProbeType,
    LinkCalibrationType,
    # New path loss and RF chain calibration models (CAL-01)
    ProbePathLossCalibration,
    RFChainCalibration,
    MultiFrequencyPathLoss,
)
from app.models.chamber import (
    ChamberConfiguration,
    ChamberType,
    CHAMBER_PRESETS,
    create_chamber_from_preset,
)
from app.models.test_plan import (
    TestPlan,
    TestCase,
    TestExecution,
    TestSequence,
    TestQueue,
    TestStep,
    TestPlanStatus,
    TestCaseType,
)
from app.models.report import (
    TestReport,
    ReportTemplate,
    ReportComparison,
    ReportSchedule,
    ReportFormat,
    ReportType,
    ReportStatus,
    TemplateType,
)
from app.models.alert import (
    Alert,
    AlertSeverity,
    AlertStatus,
)
from app.models.topology import (
    Topology,
    TopologyType,
)
from app.models.probe import (
    Probe,
    ProbePolarization,
)
from app.models.channel_calibration import (
    # Enums
    ScenarioType,
    ScenarioCondition,
    DistributionType,
    QuietZoneShape,
    FieldProbeType,
    DUTType,
    ChannelCalibrationStatus,
    # Models
    ChannelCalibrationSession,
    TemporalChannelCalibration,
    DopplerCalibration,
    SpatialCorrelationCalibration,
    AngularSpreadCalibration,
    ChannelQuietZoneCalibration,
    EISValidation,
    ChannelCalibrationValidity,
)
from app.models.switch_topology import SwitchTopology
from app.models.switch_topology_revision import SwitchTopologyRevision
from app.models.lab_profile import LabProfile
from app.models.device_project_origin import DeviceProjectOrigin
from app.models.instrument_topology_profile import InstrumentTopologyProfile
from app.models.standard_channel import StandardChannelDefinition
from app.models.dut_profile import DUTProfile

__all__ = [
    "RouteCalibrationApplication",
    "RouteCalibrationSelection",
    # System Calibration
    "SystemTRPCalibration",
    "SystemTISCalibration",
    "RepeatabilityTest",
    "ComparabilityTest",
    "CalibrationCertificate",
    "QuietZoneCalibration",
    # Probe Calibration
    "ProbeAmplitudeCalibration",
    "ProbePhaseCalibration",
    "ProbePolarizationCalibration",
    "ProbePattern",
    "LinkCalibration",
    "ProbeCalibrationValidity",
    "CalibrationStatus",
    "Polarization",
    "ProbeType",
    "LinkCalibrationType",
    # Path Loss and RF Chain Calibration (CAL-01)
    "ProbePathLossCalibration",
    "RFChainCalibration",
    "MultiFrequencyPathLoss",
    # Chamber Configuration (CAL-00)
    "ChamberConfiguration",
    "ChamberType",
    "CHAMBER_PRESETS",
    "create_chamber_from_preset",
    # Test Plan
    "TestPlan",
    "TestCase",
    "TestExecution",
    "TestSequence",
    "TestQueue",
    "TestStep",
    "TestPlanStatus",
    "TestCaseType",
    # Report
    "TestReport",
    "ReportTemplate",
    "ReportComparison",
    "ReportSchedule",
    "ReportFormat",
    "ReportType",
    "ReportStatus",
    "TemplateType",
    # Alert
    "Alert",
    "AlertSeverity",
    "AlertStatus",
    # Topology
    "Topology",
    "TopologyType",
    "SwitchTopology",
    # Lab Profile (Phase 0)
    "LabProfile",
    "DeviceProjectOrigin",
    # UXM Topology Profile (P2-1 Phase 2.1)
    "InstrumentTopologyProfile",
    "StandardChannelDefinition",
    # DUT Profile (declared capability, 三层能力交叉校验)
    "DUTProfile",
    # Channel Calibration Enums
    "ScenarioType",
    "ScenarioCondition",
    "DistributionType",
    "QuietZoneShape",
    "FieldProbeType",
    "DUTType",
    "ChannelCalibrationStatus",
    # Channel Calibration Models
    "ChannelCalibrationSession",
    "TemporalChannelCalibration",
    "DopplerCalibration",
    "SpatialCorrelationCalibration",
    "AngularSpreadCalibration",
    "ChannelQuietZoneCalibration",
    "EISValidation",
    "ChannelCalibrationValidity",
]
