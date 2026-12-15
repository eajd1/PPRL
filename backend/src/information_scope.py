"""Requested field names only; patient values never belong in request metadata."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PersonalField = Literal['first_name', 'middle_name', 'last_name', 'date_of_birth', 'sex',
                        'postcode', 'phone', 'email', 'fake_medicare_id', 'private_healthcare']
ClinicalField = Literal['visit_date', 'admission_date', 'discharge_date', 'diagnosis',
                        'treatment', 'note', 'other_visit_fields']


class RequestedDetails(BaseModel):
    model_config = ConfigDict(extra='forbid')
    fields: list[PersonalField] = Field(default_factory=list, max_length=10)
    clinical_fields: list[ClinicalField] = Field(default_factory=list, max_length=7)

    @model_validator(mode='after')
    def check_selection(self):
        if not self.fields and not self.clinical_fields:
            raise ValueError('Choose at least one detail to request')
        if len(set(self.fields)) != len(self.fields) or len(set(self.clinical_fields)) != len(self.clinical_fields):
            raise ValueError('Requested details cannot contain duplicates')
        # Canonical ordering makes equivalent requests and snapshots consistent.
        self.fields.sort()
        self.clinical_fields.sort()
        return self


def clinical_category(field):
    if field in {'diagnosis', 'diagnosis_code'}:
        return 'diagnosis'
    if field in {'visit_date', 'admission_date', 'discharge_date', 'treatment', 'note'}:
        return field
    return 'other_visit_fields'
