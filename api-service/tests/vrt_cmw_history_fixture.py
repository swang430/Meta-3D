"""仅用于隔离数据库；导入不创建应用、不替换依赖。"""
from uuid import uuid4
from app.models.test_plan import TestCase, TestExecution


def seed_source(db):
    from app.hal.base_station_mac_profile import FrozenMacTestProfile
    from app.hal.base_station_compatibility import BaseStationExecutionRequirements, MEASURE_REQUIRED_OPERATIONS
    from tests.test_p2_54_mac_profile_schema import _lte_profile
    mac = FrozenMacTestProfile.freeze(_lte_profile(duplex="tdd",uldl_configuration=1,special_subframe=1,rmc_version=1))
    source = TestCase(id=uuid4(), name="原用例（名称不是制式证据）", test_type="MIMO_OTA",
                      created_by="operator", configuration={"band": "n78"})
    snap = TestCase(id=uuid4(), name="执行时的 LTE 用例", test_type="MIMO_OTA", created_by="test_case_runner",
                    configuration={"component_carriers":[{"radio_technology":"lte","band":"B41","duplex":"tdd",
                        "bandwidth_mhz":20,"frequency_hz":2565000000,"lte_dl_earfcn":40340,"lte_transmission_mode":"TM3"}],
                        "target_tx_power_dbm":-50,"mimo_layers":2,"mac_profile":mac.model_dump(mode="json")}, tags=["case_run"])
    row = TestExecution(id=uuid4(), test_case_id=snap.id, executed_by="test_case_runner", status="completed",
        config={"source_test_case_id":str(source.id),"report_parameter_sources":{"case_name":source.name},
                "base_station_adapter_profile_freeze":{"resolution":{"adapter":"cmw500","execution_mode":"real","status":"configured"},
                    "compatibility":{"requirements": BaseStationExecutionRequirements(schema_version=1,requested_rat="lte",
                        required_operations=MEASURE_REQUIRED_OPERATIONS,mac_profile=mac).model_dump(mode="json")},
                    "mimo_ota_configuration":snap.configuration}},
        measurements={"dut_attach":{"controlled_attach":True,"rrc_connected":True,"simulated":False,
            "attach_stage_truth":[{"stage":"data_bearer_established","applied":True,"status":"confirmed",
                                   "evidence":"authoritative","exchange_ids":["attach-reply"]}]},
            "phases":{"measure":{"measurement_source":"instrument","measurement_verified":True,"simulated_sources":[],
                "sampling":{"stat_count_subframes":5000,"mac_profile_digest":mac.profile_digest},"azimuth_results":[{
                "measurement_source":"instrument","measurement_verified":True,"throughput_valid":True,
                "throughput_scope":"pcell","diagnostic_throughput_windows":[{"window_number":1,"window_id":"offline-window",
                    "started_at":"2026-12-01T08:44:17+00:00","completed_at":"2026-12-01T08:44:22+00:00",
                    "throughput_mbps":18.736}]}]}}})
    db.add_all([source,snap,row]); db.commit()
    return row
