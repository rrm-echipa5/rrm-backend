from datetime import datetime
from typing import Annotated, Any

from pydantic import Field, StrictInt, WithJsonSchema

from app.modules.resources.schemas import ApiModel, UserRef

# Valoarea unei setări: un număr întreg pozitiv sau o listă nevidă de astfel de numere.
SettingValue = StrictInt | list[StrictInt]

# La modificare, tipul se verifică în serviciu, după cheie, ca eroarea să fie pe câmpul `value`.
_POSITIVE_INT = {"type": "integer", "minimum": 1}
SettingValueInput = Annotated[
    Any,
    WithJsonSchema(
        {"oneOf": [_POSITIVE_INT, {"type": "array", "minItems": 1, "items": _POSITIVE_INT}]}
    ),
]


class AppSettingOut(ApiModel):
    """O setare globală (`AppSetting`)."""

    key: str
    value: SettingValue
    updated_at: datetime
    updated_by: UserRef | None = None


class AppSettingUpdateRequest(ApiModel):
    """Valoarea nouă a unei setări (`AppSettingUpdateRequest`)."""

    value: SettingValueInput = Field(examples=[[24, 2]])
