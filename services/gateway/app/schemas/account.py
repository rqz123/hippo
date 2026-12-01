from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict


class BootstrapRequest(BaseModel):
    family_name: str
    admin_name: str


class InviteOut(BaseModel):
    token_id: str
    family_id: str
    invitee_name: str
    role: str
    status: str
    link: str
    created_at: datetime
    expires_at: datetime
    used_by_user_id: Optional[str] = None


class InviteCreate(BaseModel):
    family_id: str
    invitee_name: str
    role: str = "user"


class BindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    channel: str
    address: str
    chat_id: Optional[str]
    username: Optional[str]
    enabled: bool


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: Optional[str]
    role: str
    family_id: Optional[str]
    joined_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    bindings: list[BindingOut] = []


class UserUpdate(BaseModel):
    display_name: Optional[str] = None
    role: Optional[str] = None
    family_id: Optional[str] = None


class FamilyCreate(BaseModel):
    name: str


class FamilyUpdate(BaseModel):
    name: str


class FamilyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    created_by: Optional[str]
    created_at: datetime
    updated_at: datetime


class FamilyDetailOut(FamilyOut):
    members: list[UserOut]
    telegram_group: Optional[str] = None


class DeviceOut(BaseModel):
    device_id: str
    user_id: str
    user_name: Optional[str] = None
    label: Optional[str]
    speak_pushes: bool
    online: bool
    last_seen: Optional[datetime]


class DeviceCreate(BaseModel):
    device_id: str
    user_id: str
    label: Optional[str] = None


class DeviceUpdate(BaseModel):
    speak_pushes: Optional[bool] = None
    label: Optional[str] = None
    user_id: Optional[str] = None


class DevicePaired(DeviceOut):
    api_key: str
    env: str


class OverviewOut(BaseModel):
    initialized: bool
    bot_username: Optional[str]
    channels: dict
    families: list[FamilyOut]
    users: list[UserOut]
