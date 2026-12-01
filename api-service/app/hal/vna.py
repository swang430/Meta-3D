"""
Vector Network Analyzer (VNA) HAL

Provides abstract interface and mock implementation for VNAs.
Primarily used for path loss calibration and S-parameter network measurements.
"""

import asyncio
import logging
from typing import Dict, Any, List
from datetime import datetime
import numpy as np

from app.hal.base import (
    InstrumentDriver,
    InstrumentStatus,
    InstrumentCapability,
    InstrumentMetrics,
)

logger = logging.getLogger(__name__)


class VNADriver(InstrumentDriver):
    """
    Abstract interface for Vector Network Analyzers (HAL Layer 2)
    """

    async def setup_sweep(self, start_freq_hz: float, stop_freq_hz: float, points: int) -> bool:
        """
        Configure frequency sweep parameters.
        """
        raise NotImplementedError

    async def measure_s_param(self, measurement: str = "S21") -> bool:
        """
        Setup and initiate an S-parameter measurement (e.g., S11, S21).
        """
        raise NotImplementedError

    async def get_trace_data(self) -> List[complex]:
        """
        Fetch the complex trace data (Real + Imaginary) from the latest sweep.
        """
        raise NotImplementedError


class MockVNA(VNADriver):
    """Fallback Mock implementation"""

    # 仪表粒度的真假标记（P1-37 引入，P1-48 S0 补上本类的漏声明）。
    # 不声明会继承基类的 "real"/False —— 这个模拟驱动就会自称真机，
    # 它 np.random 造的扫描轨迹可被下游判成实测。
    driver_source = "mock"
    simulated = True

    def __init__(self, instrument_id: str, config: Dict[str, Any]):
        super().__init__(instrument_id, config)
        self._start_freq = 1e9
        self._stop_freq = 6e9
        self._points = 201

    async def connect(self) -> bool:
        self._set_status(InstrumentStatus.CONNECTED)
        return True

    async def disconnect(self) -> bool:
        self._set_status(InstrumentStatus.DISCONNECTED)
        return True

    async def configure(self, config: Dict[str, Any]) -> bool:
        return True

    async def get_capabilities(self) -> list[InstrumentCapability]:
        return [
            InstrumentCapability(
                name="s_parameters",
                description="S11, S21, S12, S22",
                supported=True,
                parameters={"max_ports": 2}
            )
        ]

    async def get_metrics(self) -> InstrumentMetrics:
        return InstrumentMetrics(
            timestamp=datetime.utcnow(),
            metrics={"start_freq": self._start_freq, "points": self._points}
        )

    def capture_prepared_s21(self, cancelled, *, expected_model=None):
        """仅模拟仪器应答；采集、停止和错误判定与实际仪器共用。"""
        from app.hal.zna_s21_capture import capture_s21
        import time
        output_on = True
        completion_at = None
        replies = {
            "*IDN?": "Rohde-Schwarz,ZNA67-4Port,SIMULATED,0", "SYST:LANG?": "SCPI",
            "SYST:ERR?": '0,"No error"', "INIT1:CONT?": "0", "SENS1:SWE:TYPE?": "LIN",
            "SENS1:SWE:COUN?": "1", "SENS1:SWE:POIN?": "3", "CALC1:PAR:CAT?": "'Trc1,S21'",
            "*OPC?": "1", "STAT:QUES:INT:HARD:COND?": "0", "STAT:QUES:INT:HARD:EVEN?": "0",
            "CALC1:DATA:STIM?": "1000000000,1100000000,1200000000",
            "CALC1:DATA? SDAT": "0.5,0,0,0.5,-0.5,0",
        }

        def query(command):
            if command == "*ESR?":
                return "1" if completion_at is not None and time.monotonic() >= completion_at else "0"
            if command == "OUTP?":
                return "1" if output_on else "0"
            return replies[command]

        def write(command):
            nonlocal output_on, completion_at
            if command == "INIT1:IMM;*OPC":
                completion_at = time.monotonic() + 1
            elif command == "OUTP OFF":
                output_on = False
            elif command not in {"CALC1:PAR:SEL 'Trc1'", "FORM:DATA ASC", "INIT1:STOP"}:
                raise ValueError(f"模拟仪器未定义此操作 {command}")

        return capture_s21(query, write, cancelled, expected_model=expected_model)

    async def reset(self) -> bool:
        self._set_status(InstrumentStatus.READY)
        return True

    async def setup_sweep(self, start_freq_hz: float, stop_freq_hz: float, points: int) -> bool:
        self._start_freq = start_freq_hz
        self._stop_freq = stop_freq_hz
        self._points = points
        return True

    async def measure_s_param(self, measurement: str = "S21") -> bool:
        self._set_status(InstrumentStatus.BUSY)
        await asyncio.sleep(0.5)
        self._set_status(InstrumentStatus.READY)
        return True

    async def get_trace_data(self) -> List[complex]:
        # Generate dummy path loss shape (-40dB to -60dB)
        mags = np.linspace(-40, -60, self._points) + np.random.normal(0, 1, self._points)
        phases = np.random.uniform(-np.pi, np.pi, self._points)
        linear_mags = 10 ** (mags / 20)
        complex_data = linear_mags * np.exp(1j * phases)
        return complex_data.tolist()
