from datetime import date, datetime
from pydantic import BaseModel
from typing import Optional, List
from .species import SpeciesRead
from .user import UserRead
from .project import ProjectRead
from .site import SiteRead
from .sample_type import SampleTypeRead
from .storage import StorageTrayRead


class SpecimenSpeciesBase(BaseModel):
    species_id: int
    specimen_count: Optional[int] = None
    life_stage: Optional[str] = None
    sex: Optional[str] = None
    confidence: str = "Unknown"


class SpecimenSpeciesCreate(SpecimenSpeciesBase):
    pass


class SpecimenSpeciesRead(BaseModel):
    id: int
    specimen_id: int
    species_id: Optional[int] = None
    specimen_count: Optional[int] = None
    life_stage: Optional[str] = None
    sex: Optional[str] = None
    confidence: str
    created_at: datetime
    species: Optional[SpeciesRead] = None

    class Config:
        from_attributes = True


class SpecimenBase(BaseModel):
    project_id: int
    additional_project_ids: List[int] = []
    collection_date: Optional[date] = None
    collection_date_end: Optional[date] = None
    collector_id: Optional[int] = None
    collector_name: Optional[str] = None
    site_ids: List[int] = []
    sample_type_id: Optional[int] = None
    quantity_value: Optional[float] = None
    quantity_unit: Optional[str] = None
    quantity_remaining: Optional[float] = None
    collection_lat: Optional[float] = None
    collection_lon: Optional[float] = None
    collection_location_text: Optional[str] = None
    storage_location: Optional[str] = None
    storage_tray_id: Optional[int] = None
    storage_position: Optional[int] = None
    preservation_method: Optional[str] = None
    host_organism: Optional[str] = None  # legacy single value; mirrors "hosts" joined with "; "
    hosts: List[str] = []
    status: str = "active"
    notes: Optional[str] = None


class SpecimenCreate(SpecimenBase):
    specimen_code: Optional[str] = None  # admin only: custom code override
    reservation_id: Optional[int] = None  # consume a previously held code reservation
    species_associations: List[SpecimenSpeciesCreate] = []


class SpecimenUpdate(BaseModel):
    specimen_code: Optional[str] = None  # admin only: rename code
    project_id: Optional[int] = None  # admin only: move to different project
    additional_project_ids: Optional[List[int]] = None
    collection_date: Optional[date] = None
    collection_date_end: Optional[date] = None
    collector_id: Optional[int] = None
    collector_name: Optional[str] = None
    site_ids: Optional[List[int]] = None
    sample_type_id: Optional[int] = None
    quantity_value: Optional[float] = None
    quantity_unit: Optional[str] = None
    quantity_remaining: Optional[float] = None
    collection_lat: Optional[float] = None
    collection_lon: Optional[float] = None
    collection_location_text: Optional[str] = None
    storage_location: Optional[str] = None
    storage_tray_id: Optional[int] = None
    storage_position: Optional[int] = None
    preservation_method: Optional[str] = None
    host_organism: Optional[str] = None
    hosts: Optional[List[str]] = None
    status: Optional[str] = None
    notes: Optional[str] = None
    species_associations: Optional[List[SpecimenSpeciesCreate]] = None


class SpecimenBulkImportRow(BaseModel):
    specimen_code: str
    project_code: str
    collection_date: Optional[str] = None
    collection_date_end: Optional[str] = None
    collector_name: Optional[str] = None
    site_name: Optional[str] = None
    sample_type_name: Optional[str] = None
    quantity_value: Optional[float] = None
    quantity_unit: Optional[str] = None
    notes: Optional[str] = None
    species: Optional[str] = None  # semicolon-separated taxon names; unknown names are added to the taxa table


class SpecimenBulkImportRequest(BaseModel):
    rows: List[SpecimenBulkImportRow]


class SpecimenBulkImportResult(BaseModel):
    created: int
    errors: List[str]
    new_taxa: List[str] = []  # names added to the taxa table by this import


class SpecimenRead(SpecimenBase):
    id: int
    specimen_code: str
    sequence_number: int
    entered_by_id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class SpecimenDetail(SpecimenRead):
    # Individuals matching the list's species-level filters (list endpoint only)
    matching_count: Optional[int] = None
    project: Optional[ProjectRead] = None
    additional_projects: List[ProjectRead] = []
    collector: Optional[UserRead] = None
    entered_by: Optional[UserRead] = None
    sites: List[SiteRead] = []
    sample_type: Optional[SampleTypeRead] = None
    species_associations: List[SpecimenSpeciesRead] = []
    storage_tray: Optional[StorageTrayRead] = None
    restricted: bool = False

    class Config:
        from_attributes = True


class SpecimenList(BaseModel):
    items: List[SpecimenDetail]
    total: int
    skip: int
    limit: int
