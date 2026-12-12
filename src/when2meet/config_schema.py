from pydantic import Field

from src.common_config import MongoDatabaseSettings, ServiceSettingsBase, ServiceToServiceSettings


class RoomBookingIntegrationSettings(ServiceToServiceSettings):
    pass


class When2MeetSettings(ServiceSettingsBase):
    service_name: str = "when2meet"
    "Human-readable service name returned by the health endpoint"
    mongo: MongoDatabaseSettings = Field(default_factory=MongoDatabaseSettings)
    "Configuration for MongoDB"
    room_booking: RoomBookingIntegrationSettings | None = None
    "Room Booking API integration settings"
