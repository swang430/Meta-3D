"""只在该浏览器测试新建的空库里放入一个实验室及三套拓扑。"""
import os
from pathlib import Path
import sys
import uvicorn


def main():
    database = Path(sys.argv[1]).resolve() / "lab.sqlite"
    if database.exists() or os.environ["DATABASE_URL"] != "sqlite:///"+str(database) or os.environ["USE_MOCK_INSTRUMENTS"] != "true":
        raise ValueError("必须使用全新模拟实验室")
    from app.db.database import init_db, SessionLocal
    from app.main import app
    from app.models.lab_profile import LabProfile
    from app.services.road_test.network_topology_service import network_topology_service
    from app.schemas.road_test import TopologyCreate
    from tests.conftest import sample_topology_data
    init_db()
    with SessionLocal() as db:
        db.add(LabProfile(name="传导接线复用验收"))
        db.commit()
        for name in ("缺两个发射口","完整接线甲","完整接线乙"):
            data=sample_topology_data.__wrapped__()
            data["name"]=name
            data["topology_type"] = "MIMO_4x2"
            data["base_station"]["tx_ports"] = data["channel_emulator"]["input_ports"] = 4
            if name.startswith("完整"):
                for i in (3,4):
                    data["connections"].append(dict(data["connections"][0], connection_id=f"bs-{i}",source_port=i,target_port=i))
            network_topology_service.create(db,TopologyCreate.model_validate(data))
    uvicorn.run(app,host="127.0.0.1",port=int(sys.argv[2]))


if __name__=="__main__":
    main()
