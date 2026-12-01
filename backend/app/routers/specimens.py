import io
import csv
import mimetypes
import os
import uuid
from typing import Optional
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import StreamingResponse, FileResponse
from sqlalchemy import func as sql_func
from sqlalchemy.orm import Session, joinedload
from ..dependencies import get_db, get_current_user, require_admin
from ..crud.specimen import (
    get_specimen,
    get_specimens,
    matching_counts,
    create_specimen,
    update_specimen,
    delete_specimen,
)
from ..crud.project import get_project
from ..crud.storage import get_tray, get_position_occupants
from ..crud.tube_usage_log import get_usage_log, create_usage_event, update_usage_event, delete_usage_event
from ..models.specimen_species import SpecimenSpecies as SpecimenSpeciesModel
from ..schemas.specimen import (
    SpecimenDetail, SpecimenCreate, SpecimenUpdate, SpecimenList,
    SpecimenBulkImportRequest, SpecimenBulkImportResult,
)
from ..schemas.tube_usage_log import TubeUsageLogCreate, TubeUsageLogRead
from pydantic import BaseModel


class UsageRefUpdate(BaseModel):
    molecular_ref: str


class ElementaLinkPayload(BaseModel):
    specimen_code: str
    elementa_ref: str
    run_type: str
    input_quantity: Optional[float] = None
    input_quantity_unit: Optional[str] = None


class ElementaUnlinkPayload(BaseModel):
    specimen_code: str
    elementa_ref: str
from ..schemas.specimen_photo import SpecimenPhotoRead, GalleryPhoto
from ..models.tube_usage_log import TubeUsageLog
from ..models.specimen_photo import SpecimenPhoto
from ..models.user import User
from ..models.site import Site
from ..crud.site import resolve_site_ref
from ..crud.species import get_or_create_species_by_name
from ..models.sample_type import SampleType
from ..models.species import Species as SpeciesModel
from ..models.project import Project as ProjectModel
from sqlalchemy.exc import IntegrityError
from typing import Optional, List
from datetime import date, date as date_type

PHOTO_DIR = Path("/data/photos")
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".tiff", ".tif"}
MAX_PHOTO_SIZE_BYTES = 20 * 1024 * 1024  # 20 MB

router = APIRouter(prefix="/specimens", tags=["specimens"])


def _validate_storage_position(
    db: Session, tray_id: Optional[int], position: Optional[int],
    exclude_specimen_id: Optional[int] = None, check_occupancy: bool = True,
) -> None:
    if tray_id is None:
        if position is not None:
            raise HTTPException(status_code=400, detail="storage_position requires a storage_tray_id")
        return
    tray = get_tray(db, tray_id)
    if not tray:
        raise HTTPException(status_code=404, detail="Storage tray not found")
    if position is not None and not (1 <= position <= tray.capacity):
        raise HTTPException(status_code=400, detail=f"Position must be between 1 and {tray.capacity}")
    if position is not None and check_occupancy:
        occupants = [o for o in get_position_occupants(db, tray_id, position) if o.id != exclude_specimen_id]
        if occupants:
            codes = ", ".join(o.specimen_code for o in occupants)
            raise HTTPException(status_code=409, detail=f"Position {position} is already occupied by {codes}")


def _has_access(project, user) -> bool:
    if not project or not project.is_protected:
        return True
    if user.is_admin:
        return True
    return any(u.id == user.id for u in project.allowed_users)


def _mask_restricted_specimen(d: dict) -> dict:
    """Zero out sensitive fields for specimens in protected projects the user cannot access."""
    d.update({
        "collection_date": None,
        "collection_date_end": None,
        "collector_id": None,
        "collector_name": None,
        "collector": None,
        "entered_by": None,
        "site_ids": [],
        "sites": [],
        "sample_type_id": None,
        "sample_type": None,
        "quantity_value": None,
        "quantity_unit": None,
        "quantity_remaining": None,
        "collection_lat": None,
        "collection_lon": None,
        "collection_location_text": None,
        "storage_location": None,
        "storage_tray_id": None,
        "storage_position": None,
        "storage_tray": None,
        "notes": None,
        "species_associations": [],
        "restricted": True,
    })
    return d


def _storage_display(specimen) -> str:
    tray = specimen.storage_tray
    if not tray:
        return ""
    parts = [tray.unit.name if tray.unit else None, tray.name]
    label = " / ".join(p for p in parts if p)
    if specimen.storage_position is not None:
        label = f"{label} / {specimen.storage_position}"
    return label


def _label_fields(specimen):
    """Extract common label fields from a specimen."""
    first = specimen.species_associations[0] if specimen.species_associations else None
    species = ""
    if first:
        species = first.species.scientific_name if first.species else ""
    return {
        "code": specimen.specimen_code,
        "project": specimen.project.code if specimen.project else "",
        "species": species,
        "collector": specimen.collector.full_name if specimen.collector else (specimen.collector_name or ""),
        "date": (
            f"{specimen.collection_date} – {specimen.collection_date_end}"
            if specimen.collection_date and specimen.collection_date_end
            else str(specimen.collection_date) if specimen.collection_date else ""
        ),
        "storage": _storage_display(specimen),
    }


def _zpl_eppendorf_cap(f: dict) -> str:
    """~0.5" × 0.5" (101×101 dots) spot label for Eppendorf cap/lid.
    Space for specimen code and year only."""
    year = f["date"][:4] if f["date"] else ""
    return (
        "^XA\n"
        "^PW101^LL101\n"
        f"^FO3,5^A0N,18,15^FD{f['code'][:13]}^FS\n"
        f"^FO3,30^A0N,15,13^FD{f['project'][:12]}^FS\n"
        f"^FO3,52^A0N,15,13^FD{year}^FS\n"
        "^XZ\n"
    )


def _zpl_eppendorf_side(f: dict) -> str:
    """~1.75" × 0.5" (355×101 dots) side strip for Eppendorf tube."""
    return (
        "^XA\n"
        "^PW355^LL101\n"
        f"^FO5,6^A0N,28,24^FD{f['code']}^FS\n"
        f"^FO5,40^A0N,20,18^FD{f['species'][:30]}^FS\n"
        f"^FO5,66^A0N,18,16^FD{f['date']}  {f['collector'][:18]}^FS\n"
        "^XZ\n"
    )


def _zpl_falcon(f: dict) -> str:
    """~2" × 0.875" (406×177 dots) label for 20mL/50mL Falcon tube."""
    return (
        "^XA\n"
        "^PW406^LL177\n"
        f"^FO8,8^A0N,36,32^FD{f['code']}^FS\n"
        f"^FO8,52^A0N,22,20^FD{f['species'][:38]}^FS\n"
        f"^FO8,80^A0N,20,18^FDDate: {f['date']}^FS\n"
        f"^FO8,106^A0N,20,18^FDCollector: {f['collector'][:22]}^FS\n"
        f"^FO8,132^A0N,20,18^FDStorage: {f['storage'][:25]}^FS\n"
        "^XZ\n"
    )


def _zpl_bottle(f: dict) -> str:
    """~3" × 2" (610×406 dots) label for larger bottles."""
    return (
        "^XA\n"
        "^PW610^LL406\n"
        f"^FO15,15^A0N,50,46^FD{f['code']}^FS\n"
        f"^FO15,78^A0N,28,26^FDProject: {f['project']}^FS\n"
        f"^FO15,116^A0N,26,24^FD{f['species'][:45]}^FS\n"
        f"^FO15,154^A0N,24,22^FDDate: {f['date']}^FS\n"
        f"^FO15,188^A0N,24,22^FDCollector: {f['collector'][:32]}^FS\n"
        f"^FO15,222^A0N,24,22^FDStorage: {f['storage'][:36]}^FS\n"
        "^XZ\n"
    )


ZPL_TEMPLATES = {
    "standard":        lambda f: (
        "^XA\n"
        f"^FO50,50^A0N,40,40^FD{f['code']}^FS\n"
        f"^FO50,100^A0N,25,25^FDProject: {f['project']}^FS\n"
        f"^FO50,130^A0N,20,20^FDSpecies: {f['species'][:30]}^FS\n"
        f"^FO50,155^A0N,20,20^FDCollector: {f['collector']}^FS\n"
        f"^FO50,180^A0N,20,20^FDDate: {f['date']}^FS\n"
        f"^FO50,205^A0N,20,20^FDStorage: {f['storage']}^FS\n"
        "^XZ\n"
    ),
    "eppendorf_cap":   _zpl_eppendorf_cap,
    "eppendorf_side":  _zpl_eppendorf_side,
    "eppendorf_combo": lambda f: _zpl_eppendorf_cap(f) + _zpl_eppendorf_side(f),
    "falcon":          _zpl_falcon,
    "bottle":          _zpl_bottle,
}


def _generate_zpl_label(specimen, template: str = "standard") -> str:
    f = _label_fields(specimen)
    fn = ZPL_TEMPLATES.get(template, ZPL_TEMPLATES["standard"])
    return fn(f)


def _get_label_row(specimen) -> dict:
    primary = next((a for a in specimen.species_associations if a.is_primary), None)
    species_name = ""
    if primary:
        species_name = primary.species.scientific_name if primary.species else ""
    return {
        "specimen_code": specimen.specimen_code,
        "project_code": specimen.project.code if specimen.project else "",
        "species": species_name,
        "collector": specimen.collector.full_name if specimen.collector else (specimen.collector_name or ""),
        "collection_date": str(specimen.collection_date) if specimen.collection_date else "",
        "storage_location": _storage_display(specimen),
    }


LABEL_FIELDS = ["specimen_code", "project_code", "species", "collector", "collection_date", "storage_location"]


@router.get("/", response_model=SpecimenList)
def list_specimens(
    project_id: Optional[int] = None,
    collector_id: Optional[int] = None,
    species_id: Optional[int] = None,
    genus: Optional[str] = None,
    family: Optional[str] = None,
    order_name: Optional[str] = None,
    confidence: Optional[str] = None,
    life_stage: Optional[str] = None,
    sex: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    search: Optional[str] = None,
    sort_by: str = "created_at",
    sort_dir: str = "desc",
    skip: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    assoc_filters = dict(
        species_id=species_id, genus=genus, family=family, order_name=order_name,
        confidence=confidence, life_stage=life_stage, sex=sex,
    )
    items, total = get_specimens(
        db,
        project_id=project_id,
        collector_id=collector_id,
        date_from=date_from,
        date_to=date_to,
        search=search,
        sort_by=sort_by,
        sort_dir=sort_dir,
        skip=skip,
        limit=limit,
        **assoc_filters,
    )
    counts = matching_counts(db, [i.id for i in items], **assoc_filters)
    serialized = []
    for item in items:
        d = SpecimenDetail.model_validate(item).model_dump()
        if not _has_access(item.project, current_user):
            d = _mask_restricted_specimen(d)
        else:
            d["matching_count"] = counts.get(item.id, 0)
        serialized.append(d)
    return {"items": serialized, "total": total, "skip": skip, "limit": limit}


def _duplicate_code_detail(db: Session, code, project_id, exclude_id=None) -> str:
    """Explain which unique constraint an IntegrityError on a tube code hit."""
    import re
    from ..models.specimen import Specimen as SpecimenModel
    from ..models.project import Project as ProjectModel
    db.rollback()
    if not code:
        return "Could not save tube: a unique constraint was violated"
    q = db.query(SpecimenModel).filter(SpecimenModel.specimen_code == code)
    if exclude_id:
        q = q.filter(SpecimenModel.id != exclude_id)
    if q.first():
        return f"Tube code '{code}' already exists"
    project = db.get(ProjectModel, project_id) if project_id else None
    m = re.match(rf"^{re.escape(project.code)}-(\d+)$", code) if project else None
    if m:
        q = db.query(SpecimenModel).filter(
            SpecimenModel.project_id == project.id,
            SpecimenModel.sequence_number == int(m.group(1)),
        )
        if exclude_id:
            q = q.filter(SpecimenModel.id != exclude_id)
        clash = q.first()
        if clash:
            return (
                f"Tube code '{code}' clashes with existing tube '{clash.specimen_code}' "
                f"(both use number {int(m.group(1))} in project {project.code})"
            )
    return f"Tube code '{code}' conflicts with an existing tube"


@router.post("/", response_model=SpecimenDetail)
def create_new_specimen(
    specimen: SpecimenCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if specimen.specimen_code and not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Only admins can set custom tube codes")
    project = get_project(db, specimen.project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    _validate_storage_position(db, specimen.storage_tray_id, specimen.storage_position)
    try:
        return create_specimen(
            db, specimen, project, entered_by_id=current_user.id,
            reservation_id=specimen.reservation_id,
        )
    except IntegrityError:
        raise HTTPException(
            status_code=400,
            detail=_duplicate_code_detail(db, specimen.specimen_code, specimen.project_id),
        )


@router.get("/find-by-code")
def find_by_code(code: str, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    from ..models.specimen import Specimen as SpecimenModel
    specimen = db.query(SpecimenModel).filter(SpecimenModel.specimen_code == code).first()
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    return {"id": specimen.id}


@router.get("/collector-names", response_model=List[str])
def list_collector_names(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Distinct free-text collector names already used, for autocomplete."""
    from ..models.specimen import Specimen as SpecimenModel
    rows = (
        db.query(SpecimenModel.collector_name)
        .filter(SpecimenModel.collector_name.isnot(None), SpecimenModel.collector_name != "")
        .distinct()
        .order_by(SpecimenModel.collector_name)
        .all()
    )
    return [r[0] for r in rows]


@router.get("/stats")
def get_specimen_stats(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    from ..models.specimen import Specimen as SpecimenModel
    from ..models.specimen_species import SpecimenSpecies as SpecimenSpeciesModel
    from ..models.species import Species as SpeciesModel
    from ..models.sample_type import SampleType as SampleTypeModel
    from ..models.user import User as UserModel
    from ..models.project import Project as ProjectModel
    from ..models.site import Site as SiteModel
    from datetime import date

    # Total count
    total = db.query(sql_func.count(SpecimenModel.id)).scalar()

    # Total individual specimens (sum of per-species counts within tubes)
    total_individuals = db.query(
        sql_func.coalesce(sql_func.sum(sql_func.coalesce(SpecimenSpeciesModel.specimen_count, 0)), 0)
    ).scalar()

    # This month count (by collection_date)
    today = date.today()
    month_start = today.replace(day=1)
    this_month = db.query(sql_func.count(SpecimenModel.id)).filter(
        SpecimenModel.collection_date >= month_start
    ).scalar()

    # By project
    by_project_rows = (
        db.query(ProjectModel.code, sql_func.count(SpecimenModel.id))
        .join(SpecimenModel, SpecimenModel.project_id == ProjectModel.id)
        .group_by(ProjectModel.code)
        .order_by(sql_func.count(SpecimenModel.id).desc())
        .all()
    )
    by_project = [{"name": r[0], "value": r[1]} for r in by_project_rows]

    # By site/location (primary collection site)
    by_site_rows = (
        db.query(
            sql_func.coalesce(SiteModel.name, "No location"),
            sql_func.count(SpecimenModel.id)
        )
        .outerjoin(SiteModel, SpecimenModel.site_id == SiteModel.id)
        .group_by(sql_func.coalesce(SiteModel.name, "No location"))
        .order_by(sql_func.count(SpecimenModel.id).desc())
        .limit(15)
        .all()
    )
    by_site = [{"name": r[0], "value": r[1]} for r in by_site_rows]

    # By collector
    by_collector_rows = (
        db.query(
            sql_func.coalesce(UserModel.full_name, SpecimenModel.collector_name, "Unknown"),
            sql_func.count(SpecimenModel.id)
        )
        .outerjoin(UserModel, SpecimenModel.collector_id == UserModel.id)
        .group_by(sql_func.coalesce(UserModel.full_name, SpecimenModel.collector_name, "Unknown"))
        .order_by(sql_func.count(SpecimenModel.id).desc())
        .all()
    )
    by_collector = [{"name": r[0], "value": r[1]} for r in by_collector_rows]

    # By month (collection_date YYYY-MM)
    by_month_rows = (
        db.query(
            sql_func.strftime('%Y-%m', SpecimenModel.collection_date),
            sql_func.count(SpecimenModel.id)
        )
        .filter(SpecimenModel.collection_date.isnot(None))
        .group_by(sql_func.strftime('%Y-%m', SpecimenModel.collection_date))
        .order_by(sql_func.strftime('%Y-%m', SpecimenModel.collection_date))
        .all()
    )
    by_month = [{"name": r[0], "value": r[1]} for r in by_month_rows if r[0]]

    # By species
    by_species_rows = (
        db.query(
            sql_func.coalesce(SpeciesModel.scientific_name, "Unknown"),
            sql_func.count(SpecimenModel.id.distinct())
        )
        .join(SpecimenSpeciesModel, SpecimenSpeciesModel.specimen_id == SpecimenModel.id)
        .outerjoin(SpeciesModel, SpecimenSpeciesModel.species_id == SpeciesModel.id)
        .group_by(sql_func.coalesce(SpeciesModel.scientific_name, "Unknown"))
        .order_by(sql_func.count(SpecimenModel.id.distinct()).desc())
        .limit(20)
        .all()
    )
    by_species = [{"name": r[0], "value": r[1]} for r in by_species_rows]

    # By taxonomic family
    by_family_rows = (
        db.query(
            sql_func.coalesce(SpeciesModel.family, "Unknown"),
            sql_func.count(SpecimenModel.id.distinct())
        )
        .join(SpecimenSpeciesModel, SpecimenSpeciesModel.specimen_id == SpecimenModel.id)
        .outerjoin(SpeciesModel, SpecimenSpeciesModel.species_id == SpeciesModel.id)
        .group_by(sql_func.coalesce(SpeciesModel.family, "Unknown"))
        .order_by(sql_func.count(SpecimenModel.id.distinct()).desc())
        .limit(15)
        .all()
    )
    by_family = [{"name": r[0], "value": r[1]} for r in by_family_rows]

    # By sample type
    by_type_rows = (
        db.query(
            sql_func.coalesce(SampleTypeModel.name, "Unknown"),
            sql_func.count(SpecimenModel.id)
        )
        .outerjoin(SampleTypeModel, SpecimenModel.sample_type_id == SampleTypeModel.id)
        .group_by(sql_func.coalesce(SampleTypeModel.name, "Unknown"))
        .order_by(sql_func.count(SpecimenModel.id).desc())
        .all()
    )
    by_sample_type = [{"name": r[0], "value": r[1]} for r in by_type_rows]

    # By storage tray (fridge/freezer + tray)
    from ..models.storage import StorageUnit as StorageUnitModel, StorageTray as StorageTrayModel

    by_storage_rows = (
        db.query(
            sql_func.coalesce(
                StorageUnitModel.name + " / " + StorageTrayModel.name, "Not assigned"
            ),
            sql_func.count(SpecimenModel.id)
        )
        .select_from(SpecimenModel)
        .outerjoin(StorageTrayModel, SpecimenModel.storage_tray_id == StorageTrayModel.id)
        .outerjoin(StorageUnitModel, StorageTrayModel.unit_id == StorageUnitModel.id)
        .group_by(sql_func.coalesce(StorageUnitModel.name + " / " + StorageTrayModel.name, "Not assigned"))
        .order_by(sql_func.count(SpecimenModel.id).desc())
        .limit(15)
        .all()
    )
    by_storage = [{"name": r[0], "value": r[1]} for r in by_storage_rows]

    # Recent 10 specimens
    from ..crud.specimen import get_specimens
    recent_items, _ = get_specimens(db, skip=0, limit=10, sort_by="created_at", sort_dir="desc")
    recent = [SpecimenDetail.model_validate(s) for s in recent_items]

    # Low qty specimens (remaining < 25% of original)
    low_qty_items = (
        db.query(SpecimenModel)
        .filter(
            SpecimenModel.quantity_value.isnot(None),
            SpecimenModel.quantity_remaining.isnot(None),
            SpecimenModel.quantity_value > 0,
            SpecimenModel.quantity_remaining < SpecimenModel.quantity_value * 0.25,
        )
        .order_by((SpecimenModel.quantity_remaining / SpecimenModel.quantity_value))
        .limit(20)
        .all()
    )
    low_qty_ids = [s.id for s in low_qty_items]
    low_qty_loaded = []
    if low_qty_ids:
        from ..crud.specimen import get_specimen
        for sid in low_qty_ids:
            s = get_specimen(db, sid)
            if s:
                low_qty_loaded.append(SpecimenDetail.model_validate(s))

    return {
        "total": total,
        "total_individuals": total_individuals,
        "this_month": this_month,
        "by_project": by_project,
        "by_site": by_site,
        "by_collector": by_collector,
        "by_month": by_month,
        "by_species": by_species,
        "by_family": by_family,
        "by_sample_type": by_sample_type,
        "by_storage": by_storage,
        "recent": [r.model_dump() for r in recent],
        "low_qty": [s.model_dump() for s in low_qty_loaded],
    }


@router.get("/photos/recent", response_model=List[GalleryPhoto])
def recent_photos(
    limit: int = 12,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Most recently uploaded photos, excluding those in protected projects the user cannot access."""
    from ..models.specimen import Specimen as SpecimenModel
    limit = max(1, min(limit, 50))
    out: List[GalleryPhoto] = []
    offset = 0
    # Over-fetch in batches so restricted photos don't leave the gallery short.
    while len(out) < limit:
        rows = (
            db.query(SpecimenPhoto, SpecimenModel)
            .join(SpecimenModel, SpecimenModel.id == SpecimenPhoto.specimen_id)
            .options(joinedload(SpecimenModel.project))
            .order_by(SpecimenPhoto.uploaded_at.desc(), SpecimenPhoto.id.desc())
            .offset(offset)
            .limit(limit * 2)
            .all()
        )
        if not rows:
            break
        for photo, specimen in rows:
            if _has_access(specimen.project, current_user):
                out.append(GalleryPhoto(
                    id=photo.id,
                    specimen_id=specimen.id,
                    specimen_code=specimen.specimen_code,
                    caption=photo.caption,
                    uploaded_at=photo.uploaded_at,
                ))
                if len(out) == limit:
                    break
        offset += len(rows)
    return out


@router.get("/{specimen_id}", response_model=SpecimenDetail)
def read_specimen(
    specimen_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    if not _has_access(specimen.project, current_user):
        return _mask_restricted_specimen(SpecimenDetail.model_validate(specimen).model_dump())
    return specimen


@router.put("/{specimen_id}", response_model=SpecimenDetail)
def update_existing_specimen(
    specimen_id: int,
    specimen_update: SpecimenUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    if (
        specimen_update.specimen_code is not None
        and specimen_update.specimen_code != specimen.specimen_code
        and not current_user.is_admin
    ):
        raise HTTPException(status_code=403, detail="Only admins can change tube codes")
    if (
        specimen_update.project_id is not None
        and specimen_update.project_id != specimen.project_id
        and not current_user.is_admin
    ):
        raise HTTPException(status_code=403, detail="Only admins can move tubes between projects")
    provided = specimen_update.model_dump(exclude_unset=True)
    new_tray_id = provided.get("storage_tray_id", specimen.storage_tray_id)
    new_position = provided.get("storage_position", specimen.storage_position)
    location_changed = (new_tray_id, new_position) != (specimen.storage_tray_id, specimen.storage_position)
    _validate_storage_position(
        db,
        new_tray_id,
        new_position,
        exclude_specimen_id=specimen.id,
        check_occupancy=location_changed,
    )
    try:
        return update_specimen(db, specimen, specimen_update)
    except IntegrityError:
        raise HTTPException(
            status_code=400,
            detail=_duplicate_code_detail(
                db, specimen_update.specimen_code or specimen.specimen_code,
                specimen_update.project_id or specimen.project_id, exclude_id=specimen_id,
            ),
        )


@router.delete("/{specimen_id}")
def delete_existing_specimen(
    specimen_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    delete_specimen(db, specimen)
    return {"message": "Specimen deleted"}


@router.get("/{specimen_id}/label")
def get_specimen_label(
    specimen_id: int,
    format: str = "zpl",
    template: str = "standard",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    if not _has_access(specimen.project, current_user):
        raise HTTPException(status_code=403, detail="Access restricted")

    if format == "zpl":
        content = _generate_zpl_label(specimen, template)
        return StreamingResponse(
            io.BytesIO(content.encode()),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{specimen.specimen_code}_{template}.zpl"'
            },
        )
    else:
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=LABEL_FIELDS)
        writer.writeheader()
        writer.writerow(_get_label_row(specimen))
        return StreamingResponse(
            io.BytesIO(output.getvalue().encode()),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="{specimen.specimen_code}_label.csv"'
            },
        )


@router.post("/link-elementa")
def link_elementa_run(
    payload: ElementaLinkPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from ..models.specimen import Specimen as SpecimenModel
    specimen = db.query(SpecimenModel).filter(SpecimenModel.specimen_code == payload.specimen_code).first()
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found in Tessera")
    usage = TubeUsageLog(
        specimen_id=specimen.id,
        date=date.today(),
        quantity_taken=payload.input_quantity or 0,
        unit=payload.input_quantity_unit or "Elementa",
        purpose=payload.run_type,
        taken_by_id=current_user.id,
        molecular_ref=payload.elementa_ref,
    )
    db.add(usage)
    db.commit()
    return {"ok": True, "usage_id": usage.id}


@router.delete("/unlink-elementa")
def unlink_elementa_run(
    payload: ElementaUnlinkPayload,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    from ..models.specimen import Specimen as SpecimenModel
    specimen = db.query(SpecimenModel).filter(SpecimenModel.specimen_code == payload.specimen_code).first()
    if not specimen:
        return {"ok": False}
    updated = (
        db.query(TubeUsageLog)
        .filter(
            TubeUsageLog.specimen_id == specimen.id,
            TubeUsageLog.molecular_ref == payload.elementa_ref,
        )
        .update({"molecular_ref": None})
    )
    db.commit()
    return {"ok": True, "cleared": updated}


@router.get("/{specimen_id}/usage", response_model=List[TubeUsageLogRead])
def list_usage_log(
    specimen_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    if not _has_access(specimen.project, current_user):
        raise HTTPException(status_code=403, detail="Access restricted")
    return get_usage_log(db, specimen_id)


@router.post("/{specimen_id}/usage", response_model=TubeUsageLogRead)
def record_usage(
    specimen_id: int,
    usage: TubeUsageLogCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from ..models.specimen import Specimen as SpecimenModel
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    if not _has_access(specimen.project, current_user):
        raise HTTPException(status_code=403, detail="Access restricted")
    entry = create_usage_event(db, specimen, usage, taken_by_id=current_user.id)

    # If non-destructive transfer to an existing destination tube, copy
    # collection metadata and species that are missing from the destination.
    if usage.non_destructive and usage.destination_tube:
        dest = db.query(SpecimenModel).filter(
            SpecimenModel.specimen_code == usage.destination_tube
        ).first()
        if dest:
            # Copy collection metadata only where destination fields are blank
            if dest.collection_date is None and specimen.collection_date:
                dest.collection_date = specimen.collection_date
            if dest.collection_date_end is None and specimen.collection_date_end:
                dest.collection_date_end = specimen.collection_date_end
            if dest.collector_id is None and dest.collector_name is None:
                dest.collector_id = specimen.collector_id
                dest.collector_name = specimen.collector_name
            if dest.collection_lat is None and specimen.collection_lat is not None:
                dest.collection_lat = specimen.collection_lat
                dest.collection_lon = specimen.collection_lon
            if dest.collection_location_text is None and specimen.collection_location_text:
                dest.collection_location_text = specimen.collection_location_text
            if dest.sample_type_id is None and specimen.sample_type_id:
                dest.sample_type_id = specimen.sample_type_id
            if dest.quantity_unit is None and usage.unit:
                dest.quantity_unit = usage.unit
            # Initialise quantity on the destination from the transferred amount
            if dest.quantity_value is None and usage.quantity_taken:
                dest.quantity_value = usage.quantity_taken
                dest.quantity_remaining = usage.quantity_taken
            # Copy sites that aren't already on the destination
            existing_site_ids = {s.id for s in dest.sites}
            for site in specimen.sites:
                if site.id not in existing_site_ids:
                    dest.sites.append(site)
            # Copy only the transferred species to the destination.
            # Use breakdown counts when available (tells us exactly which
            # species and how many moved). Fall back to the single species
            # if there's only one and no breakdown.
            if not dest.species_associations:
                def _assoc_label(a) -> str:
                    name = a.species.scientific_name if a.species else 'Unknown'
                    return ' '.join(p for p in [name, a.life_stage, a.sex] if p)

                if usage.breakdown:
                    breakdown_map = {item.label: item.count for item in usage.breakdown}
                    for src_assoc in specimen.species_associations:
                        label = _assoc_label(src_assoc)
                        if label in breakdown_map:
                            db.add(SpecimenSpeciesModel(
                                specimen_id=dest.id,
                                species_id=src_assoc.species_id,
                                specimen_count=breakdown_map[label],
                                life_stage=src_assoc.life_stage,
                                sex=src_assoc.sex,
                                confidence=src_assoc.confidence,
                            ))
                elif len(specimen.species_associations) == 1:
                    src_assoc = specimen.species_associations[0]
                    db.add(SpecimenSpeciesModel(
                        specimen_id=dest.id,
                        species_id=src_assoc.species_id,
                        specimen_count=int(usage.quantity_taken) if usage.quantity_taken else src_assoc.specimen_count,
                        life_stage=src_assoc.life_stage,
                        sex=src_assoc.sex,
                        confidence=src_assoc.confidence,
                    ))
            db.commit()

    return entry


@router.patch("/{specimen_id}/usage/{entry_id}/ref", response_model=TubeUsageLogRead)
def set_usage_ref(
    specimen_id: int,
    entry_id: int,
    body: UsageRefUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    entry = db.query(TubeUsageLog).filter(
        TubeUsageLog.id == entry_id,
        TubeUsageLog.specimen_id == specimen_id,
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Usage entry not found")
    entry.molecular_ref = body.molecular_ref
    db.commit()
    db.refresh(entry)
    return entry


@router.patch("/{specimen_id}/usage/{entry_id}", response_model=TubeUsageLogRead)
def update_usage_entry(
    specimen_id: int,
    entry_id: int,
    usage: TubeUsageLogCreate,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    entry = db.query(TubeUsageLog).filter(
        TubeUsageLog.id == entry_id,
        TubeUsageLog.specimen_id == specimen_id,
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Usage entry not found")
    return update_usage_event(db, specimen, entry, usage)


@router.delete("/{specimen_id}/usage/{entry_id}")
def delete_usage_entry(
    specimen_id: int,
    entry_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    entry = db.query(TubeUsageLog).filter(
        TubeUsageLog.id == entry_id,
        TubeUsageLog.specimen_id == specimen_id,
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Usage entry not found")
    delete_usage_event(db, specimen, entry)
    return {"message": "Usage entry deleted"}


@router.post("/bulk-import", response_model=SpecimenBulkImportResult)
def bulk_import_specimens(
    body: SpecimenBulkImportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    from sqlalchemy import func as sqlfunc
    from ..models.specimen import Specimen
    from ..models.specimen_species import SpecimenSpecies
    created = 0
    errors: List[str] = []
    new_taxa: List[str] = []  # names not in the taxa table, added during this import

    for i, row in enumerate(body.rows):
        row_num = i + 1
        row_new_taxa: List[str] = []  # only kept if the row's savepoint commits
        try:
            with db.begin_nested():
                project = db.query(ProjectModel).filter(ProjectModel.code == row.project_code).first()
                if not project:
                    errors.append(f"Row {row_num} ({row.specimen_code}): Project '{row.project_code}' not found")
                    continue

                existing = db.query(Specimen).filter(Specimen.specimen_code == row.specimen_code).first()
                if existing:
                    errors.append(f"Row {row_num}: Code '{row.specimen_code}' already exists")
                    continue

                site_id = None
                site_obj = None
                if row.site_name:
                    site_obj, site_err = resolve_site_ref(db, row.site_name)
                    if site_err:
                        errors.append(f"Row {row_num} ({row.specimen_code}): {site_err}")
                        continue
                    site_id = site_obj.id

                sample_type_id = None
                if row.sample_type_name:
                    st = db.query(SampleType).filter(SampleType.name == row.sample_type_name).first()
                    if st:
                        sample_type_id = st.id

                collection_date = None
                if row.collection_date:
                    try:
                        collection_date = date_type.fromisoformat(row.collection_date)
                    except ValueError:
                        pass

                collection_date_end = None
                if row.collection_date_end:
                    try:
                        collection_date_end = date_type.fromisoformat(row.collection_date_end)
                    except ValueError:
                        pass

                max_seq = (
                    db.query(sqlfunc.max(Specimen.sequence_number))
                    .filter(Specimen.project_id == project.id)
                    .scalar()
                )
                next_seq = (max_seq or 0) + 1

                qty_remaining = row.quantity_value

                db_specimen = Specimen(
                    specimen_code=row.specimen_code,
                    project_id=project.id,
                    sequence_number=next_seq,
                    collection_date=collection_date,
                    collection_date_end=collection_date_end,
                    collector_name=row.collector_name or None,
                    entered_by_id=current_user.id,
                    site_id=site_id,
                    sample_type_id=sample_type_id,
                    quantity_value=row.quantity_value,
                    quantity_unit=row.quantity_unit or None,
                    quantity_remaining=qty_remaining,
                    notes=row.notes or None,
                    sites=[site_obj] if site_obj else [],
                )
                db.add(db_specimen)
                db.flush()

                if row.species:
                    valid_confidences = {'Confirmed', 'Probable', 'Possible', 'Unknown'}
                    for sp_entry in row.species.split(';'):
                        sp_entry = sp_entry.strip()
                        if not sp_entry:
                            continue
                        parts = [p.strip() for p in sp_entry.split('|')]
                        sp_name = parts[0]
                        if not sp_name:
                            continue
                        sp_count = None
                        if len(parts) > 1 and parts[1]:
                            try:
                                sp_count = int(parts[1])
                            except ValueError:
                                pass
                        life_stage = parts[2] if len(parts) > 2 and parts[2] else None
                        sex = parts[3] if len(parts) > 3 and parts[3] else None
                        confidence = parts[4] if len(parts) > 4 and parts[4] in valid_confidences else 'Unknown'
                        sp, was_created = get_or_create_species_by_name(db, sp_name)
                        if was_created:
                            row_new_taxa.append(sp.scientific_name)
                        assoc = SpecimenSpecies(
                            specimen_id=db_specimen.id,
                            species_id=sp.id,
                            specimen_count=sp_count,
                            life_stage=life_stage,
                            sex=sex,
                            confidence=confidence,
                            is_primary=False,
                        )
                        db.add(assoc)

                created += 1
            new_taxa.extend(row_new_taxa)
        except Exception as e:
            errors.append(f"Row {row_num} ({row.specimen_code}): {str(e)}")

    db.commit()
    return {"created": created, "errors": errors, "new_taxa": new_taxa}


@router.post("/bulk-label")
def bulk_label(
    body: dict,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    specimen_ids = body.get("specimen_ids", [])
    fmt = body.get("format", "zpl")
    specimens = [get_specimen(db, sid) for sid in specimen_ids]
    specimens = [s for s in specimens if s is not None]

    if fmt == "zpl":
        tmpl = body.get("template", "standard")
        content = "".join(_generate_zpl_label(s, tmpl) for s in specimens)
        return StreamingResponse(
            io.BytesIO(content.encode()),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="labels_{tmpl}.zpl"'},
        )
    else:
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=LABEL_FIELDS)
        writer.writeheader()
        for s in specimens:
            writer.writerow(_get_label_row(s))
        return StreamingResponse(
            io.BytesIO(output.getvalue().encode()),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="labels.csv"'},
        )


# ── Photo endpoints ────────────────────────────────────────────────────────────

@router.get("/{specimen_id}/photos", response_model=List[SpecimenPhotoRead])
def list_photos(
    specimen_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    if not _has_access(specimen.project, current_user):
        raise HTTPException(status_code=403, detail="Access restricted")
    return (
        db.query(SpecimenPhoto)
        .options(joinedload(SpecimenPhoto.uploaded_by))
        .filter(SpecimenPhoto.specimen_id == specimen_id)
        .order_by(SpecimenPhoto.uploaded_at)
        .all()
    )


@router.post("/{specimen_id}/photos", response_model=SpecimenPhotoRead)
async def upload_photo(
    specimen_id: int,
    file: UploadFile = File(...),
    caption: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    specimen = get_specimen(db, specimen_id)
    if not specimen:
        raise HTTPException(status_code=404, detail="Specimen not found")
    if not _has_access(specimen.project, current_user):
        raise HTTPException(status_code=403, detail="Access restricted")

    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"File type not allowed. Accepted: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    stored_name = f"{uuid.uuid4()}{ext}"
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    file_path = PHOTO_DIR / stored_name

    content = await file.read()
    if len(content) > MAX_PHOTO_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File too large. Maximum size is {MAX_PHOTO_SIZE_BYTES // (1024 * 1024)} MB",
        )
    with open(file_path, "wb") as f:
        f.write(content)

    photo = SpecimenPhoto(
        specimen_id=specimen_id,
        filename=stored_name,
        original_filename=file.filename or stored_name,
        caption=caption or None,
        uploaded_by_id=current_user.id,
    )
    db.add(photo)
    db.commit()
    db.refresh(photo)
    # reload with uploader
    return (
        db.query(SpecimenPhoto)
        .options(joinedload(SpecimenPhoto.uploaded_by))
        .filter(SpecimenPhoto.id == photo.id)
        .first()
    )


@router.get("/{specimen_id}/photos/{photo_id}/file")
def get_photo_file(
    specimen_id: int,
    photo_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    photo = (
        db.query(SpecimenPhoto)
        .filter(SpecimenPhoto.id == photo_id, SpecimenPhoto.specimen_id == specimen_id)
        .first()
    )
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")
    file_path = PHOTO_DIR / photo.filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Photo file not found on disk")
    media_type = mimetypes.guess_type(photo.filename)[0] or "application/octet-stream"
    return FileResponse(str(file_path), media_type=media_type)


@router.delete("/{specimen_id}/photos/{photo_id}")
def delete_photo(
    specimen_id: int,
    photo_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    photo = (
        db.query(SpecimenPhoto)
        .filter(SpecimenPhoto.id == photo_id, SpecimenPhoto.specimen_id == specimen_id)
        .first()
    )
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")
    if photo.uploaded_by_id != current_user.id and not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Not authorised to delete this photo")
    file_path = PHOTO_DIR / photo.filename
    if file_path.exists():
        os.unlink(file_path)
    db.delete(photo)
    db.commit()
    return {"message": "Photo deleted"}
