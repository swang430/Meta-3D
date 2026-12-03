"""独立保存设备构建来源，更新实验室接线或校准时保留原有构建依据。"""
from sqlalchemy import Column, JSON, String
from app.db.database import Base


class DeviceProjectOrigin(Base):
    __tablename__ = "device_project_origins"
    configuration_key = Column(String(64), primary_key=True)
    record = Column(JSON, nullable=False)
