import re
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy import and_, or_
from sqlalchemy import select as db_select
from ..models.specimen import Specimen, specimen_additional_projects_table
from ..models.specimen_species import SpecimenSpecies
from ..models.specimen_host import SpecimenHost
from ..models.specimen_code_reservation import SpecimenCodeReservation
from ..models.project import Project
from ..models.site import Site
from ..models.storage import StorageTray
from ..models.species import Species
from ..schemas.specimen import SpecimenCreate, SpecimenUpdate
from typing import Optional, List, Tuple
from datetime import date, datetime, timedelta, timezone

RESERVATION_TTL_MINUTES = 20


def _association_conditions(
    species_id=None, genus=None, family=None, order_name=None,
    confidence=None, life_stage=None, sex=None,
):
    """Conditions one specimen_species row must meet to match the species-level filters.

    genus/family/order_name match every taxon in that group, including the
    "<Genus> sp." entry for uncertain identifications.
    """
    conds = []
    if species_id:
        conds.append(SpecimenSpecies.species_id == species_id)
    taxon_conds = []
    if genus:
        taxon_conds.append(func.lower(Species.genus) == genus.lower())
    if family:
        taxon_conds.append(func.lower(Species.family) == family.lower())
    if order_name:
        taxon_conds.append(func.lower(Species.order_name) == order_name.lower())
    if taxon_conds:
        conds.append(SpecimenSpecies.species_id.in_(
            db_select(Species.id).where(and_(*taxon_conds))
        ))
    if confidence:
        conds.append(SpecimenSpecies.confidence == confidence)
    if life_stage:
        conds.append(SpecimenSpecies.life_stage == life_stage)
    if sex:
        conds.append(SpecimenSpecies.sex == sex)
    return conds


def matching_count_expr(**filters):
    """Correlated subquery: how many individuals in a tube match the species-level
    filters (sum of specimen_count over matching rows; a row with no count counts as 1)."""
    conds = _association_conditions(**filters)
    return (
        db_select(func.coalesce(func.sum(func.coalesce(SpecimenSpecies.specimen_count, 1)), 0))
        .where(SpecimenSpecies.specimen_id == Specimen.id, *conds)
        .correlate(Specimen)
        .scalar_subquery()
    )


def _build_base_query(
    db: Session,
    project_id=None,
    collector_id=None,
    species_id=None,
    site_id=None,
    confidence=None,
    life_stage=None,
    sex=None,
    date_from=None,
    date_to=None,
    search=None,
    genus=None,
    family=None,
    order_name=None,
):
    query = db.query(Specimen).options(
        joinedload(Specimen.project),
        joinedload(Specimen.additional_projects),
        joinedload(Specimen.collector),
        joinedload(Specimen.site),
        joinedload(Specimen.sites),
        selectinload(Specimen.host_links),
        joinedload(Specimen.sample_type),
        joinedload(Specimen.species_associations).joinedload(SpecimenSpecies.species),
        joinedload(Specimen.storage_tray).joinedload(StorageTray.unit),
    )
    if project_id:
        query = query.filter(
            or_(
                Specimen.project_id == project_id,
                Specimen.additional_projects.any(Project.id == project_id),
            )
        ).distinct()
    if collector_id:
        query = query.filter(Specimen.collector_id == collector_id)
    if site_id:
        query = query.filter(
            or_(
                Specimen.site_id == site_id,
                Specimen.sites.any(Site.id == site_id),
            )
        ).distinct()
    # All species-level filters must match the same association row
    assoc_conds = _association_conditions(
        species_id=species_id, genus=genus, family=family, order_name=order_name,
        confidence=confidence, life_stage=life_stage, sex=sex,
    )
    if assoc_conds:
        query = query.filter(Specimen.species_associations.any(and_(*assoc_conds)))
    if date_from:
        query = query.filter(Specimen.collection_date >= date_from)
    if date_to:
        query = query.filter(Specimen.collection_date <= date_to)
    if search:
        query = query.filter(
            Specimen.specimen_code.ilike(f"%{search}%")
            | Specimen.collection_location_text.ilike(f"%{search}%")
            | Specimen.notes.ilike(f"%{search}%")
        )
    return query


def get_specimens(
    db: Session,
    project_id=None,
    collector_id=None,
    species_id=None,
    confidence=None,
    life_stage=None,
    sex=None,
    date_from=None,
    date_to=None,
    search=None,
    genus=None,
    family=None,
    order_name=None,
    sort_by="created_at",
    sort_dir="desc",
    skip: int = 0,
    limit: int = 50,
) -> Tuple[List[Specimen], int]:
    """Returns (items, total). With sort_by="matching_count" tubes are ordered by how
    many individuals match the species-level filters (all individuals if none are set)."""
    assoc_filters = dict(
        species_id=species_id, genus=genus, family=family, order_name=order_name,
        confidence=confidence, life_stage=life_stage, sex=sex,
    )
    query = _build_base_query(
        db,
        project_id=project_id,
        collector_id=collector_id,
        date_from=date_from,
        date_to=date_to,
        search=search,
        **assoc_filters,
    )
    total = query.count()

    if sort_by == "matching_count":
        sort_col = matching_count_expr(**assoc_filters)
    elif sort_by in SORTABLE_COLUMNS:
        sort_col = getattr(Specimen, sort_by)
    else:
        sort_col = Specimen.created_at
    if sort_dir == "desc":
        query = query.order_by(sort_col.desc(), Specimen.specimen_code.asc())
    else:
        query = query.order_by(sort_col.asc(), Specimen.specimen_code.asc())

    items = query.offset(skip).limit(limit).all()
    return items, total


def matching_counts(db: Session, specimen_ids: List[int], **assoc_filters) -> dict:
    """{specimen_id: matching individual count} for a page of tubes."""
    if not specimen_ids:
        return {}
    conds = _association_conditions(**assoc_filters)
    rows = (
        db.query(
            SpecimenSpecies.specimen_id,
            func.sum(func.coalesce(SpecimenSpecies.specimen_count, 1)),
        )
        .filter(SpecimenSpecies.specimen_id.in_(specimen_ids), *conds)
        .group_by(SpecimenSpecies.specimen_id)
        .all()
    )
    return {sid: int(n or 0) for sid, n in rows}


SORTABLE_COLUMNS = {"created_at", "updated_at", "specimen_code", "collection_date", "sequence_number"}


def get_specimen(db: Session, specimen_id: int) -> Optional[Specimen]:
    return (
        db.query(Specimen)
        .options(
            joinedload(Specimen.project),
            joinedload(Specimen.additional_projects),
            joinedload(Specimen.collector),
            joinedload(Specimen.site),
            joinedload(Specimen.sites),
            selectinload(Specimen.host_links),
            joinedload(Specimen.sample_type),
            joinedload(Specimen.species_associations).joinedload(SpecimenSpecies.species),
            joinedload(Specimen.storage_tray).joinedload(StorageTray.unit),
        )
        .filter(Specimen.id == specimen_id)
        .first()
    )


def _purge_expired_reservations(db: Session, project_id: int) -> None:
    db.query(SpecimenCodeReservation).filter(
        SpecimenCodeReservation.project_id == project_id,
        SpecimenCodeReservation.expires_at < datetime.now(timezone.utc),
    ).delete(synchronize_session=False)
    db.commit()


def _reserve_next_code_attempt(
    db: Session, project: Project, user_id: int
) -> SpecimenCodeReservation:
    _purge_expired_reservations(db, project.id)
    max_specimen_seq = (
        db.query(func.max(Specimen.sequence_number))
        .filter(Specimen.project_id == project.id)
        .filter(Specimen.sequence_number >= 0)
        .scalar()
    ) or 0
    max_reserved_seq = (
        db.query(func.max(SpecimenCodeReservation.sequence_number))
        .filter(SpecimenCodeReservation.project_id == project.id)
        .scalar()
    ) or 0
    seq_number = max(max_specimen_seq, max_reserved_seq) + 1
    code = f"{project.code}-{str(seq_number).zfill(3)}"
    reservation = SpecimenCodeReservation(
        project_id=project.id,
        sequence_number=seq_number,
        code=code,
        reserved_by_id=user_id,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=RESERVATION_TTL_MINUTES),
    )
    db.add(reservation)
    db.commit()
    db.refresh(reservation)
    return reservation


def reserve_next_code(db: Session, project: Project, user_id: int) -> SpecimenCodeReservation:
    """Atomically claim the next auto-generated code for a project.

    Unlike a plain preview, this actually holds the sequence number (via a
    reservation row sharing the same project+sequence uniqueness as real
    tubes) so nobody else is offered the same code. Expires after
    RESERVATION_TTL_MINUTES if never consumed by create_specimen().
    """
    try:
        return _reserve_next_code_attempt(db, project, user_id)
    except IntegrityError:
        db.rollback()
        return _reserve_next_code_attempt(db, project, user_id)


def release_reservation(db: Session, reservation_id: int, project_id: int) -> None:
    db.query(SpecimenCodeReservation).filter(
        SpecimenCodeReservation.id == reservation_id,
        SpecimenCodeReservation.project_id == project_id,
    ).delete(synchronize_session=False)
    db.commit()


def _sequence_for_code(db: Session, project: Project, code: str) -> int:
    # If the custom code matches the project format (e.g. XPG-000), parse
    # the sequence number directly so the auto-counter stays consistent.
    m = re.match(rf"^{re.escape(project.code)}-(\d+)$", code)
    if m:
        return int(m.group(1))
    # Non-matching format: use a unique negative value so it never
    # interferes with the positive auto-generated sequence.
    min_seq = (
        db.query(func.min(Specimen.sequence_number))
        .filter(Specimen.project_id == project.id)
        .filter(Specimen.sequence_number < 0)
        .scalar()
    ) or 0
    return min_seq - 1


def _create_specimen_attempt(
    db: Session,
    specimen_data: SpecimenCreate,
    project: Project,
    entered_by_id: int,
    reserved_sequence: Optional[int] = None,
    reserved_code: Optional[str] = None,
) -> Specimen:
    if specimen_data.specimen_code:
        code = specimen_data.specimen_code
        seq_number = _sequence_for_code(db, project, code)
    elif reserved_sequence is not None and reserved_code is not None:
        # Consuming a held reservation — use its exact sequence/code rather
        # than recomputing MAX+1 (which is what the reservation exists to avoid).
        seq_number = reserved_sequence
        code = reserved_code
    else:
        # Auto-generate: only consider non-negative sequence numbers so custom
        # non-matching codes (stored as negatives) don't skew the counter. Also
        # skip numbers currently on hold via an active reservation, so a create
        # that bypasses the reserve step (bulk import, stale client) can't steal
        # a number someone else's form has already reserved.
        max_seq = (
            db.query(func.max(Specimen.sequence_number))
            .filter(Specimen.project_id == project.id)
            .filter(Specimen.sequence_number >= 0)
            .scalar()
        ) or 0
        max_reserved_seq = (
            db.query(func.max(SpecimenCodeReservation.sequence_number))
            .filter(SpecimenCodeReservation.project_id == project.id)
            .filter(SpecimenCodeReservation.expires_at >= datetime.now(timezone.utc))
            .scalar()
        ) or 0
        seq_number = max(max_seq, max_reserved_seq) + 1
        code = f"{project.code}-{str(seq_number).zfill(3)}"

    # Initialise quantity_remaining = quantity_value when first set
    qty_remaining = specimen_data.quantity_remaining
    if qty_remaining is None and specimen_data.quantity_value is not None:
        qty_remaining = specimen_data.quantity_value

    site_objs = db.query(Site).filter(Site.id.in_(specimen_data.site_ids)).all() if specimen_data.site_ids else []
    first_site_id = site_objs[0].id if site_objs else None

    additional_project_objs = (
        db.query(Project).filter(Project.id.in_(specimen_data.additional_project_ids)).all()
        if specimen_data.additional_project_ids else []
    )

    db_specimen = Specimen(
        specimen_code=code,
        project_id=specimen_data.project_id,
        sequence_number=seq_number,
        collection_date=specimen_data.collection_date,
        collection_date_end=specimen_data.collection_date_end,
        collector_id=specimen_data.collector_id,
        collector_name=specimen_data.collector_name,
        entered_by_id=entered_by_id,
        site_id=first_site_id,
        sample_type_id=specimen_data.sample_type_id,
        quantity_value=specimen_data.quantity_value,
        quantity_unit=specimen_data.quantity_unit,
        quantity_remaining=qty_remaining,
        collection_lat=specimen_data.collection_lat,
        collection_lon=specimen_data.collection_lon,
        collection_location_text=specimen_data.collection_location_text,
        storage_location=specimen_data.storage_location,
        storage_tray_id=specimen_data.storage_tray_id,
        storage_position=specimen_data.storage_position,
        preservation_method=specimen_data.preservation_method,
        status=specimen_data.status or "active",
        notes=specimen_data.notes,
        sites=site_objs,
        additional_projects=additional_project_objs,
    )
    # "hosts" wins; a client that only sends the old host_organism still works
    _apply_hosts(db_specimen, specimen_data.hosts or [specimen_data.host_organism])
    db.add(db_specimen)
    db.flush()

    for assoc in specimen_data.species_associations:
        db_assoc = SpecimenSpecies(
            specimen_id=db_specimen.id,
            species_id=assoc.species_id,
            specimen_count=assoc.specimen_count,
            life_stage=assoc.life_stage,
            sex=assoc.sex,
            confidence=assoc.confidence,
        )
        db.add(db_assoc)

    db.commit()
    db.refresh(db_specimen)
    return db_specimen


def create_specimen(
    db: Session,
    specimen_data: SpecimenCreate,
    project: Project,
    entered_by_id: int,
    reservation_id: Optional[int] = None,
) -> Specimen:
    reservation = None
    reserved_sequence = reserved_code = None
    if reservation_id and not specimen_data.specimen_code:
        reservation = (
            db.query(SpecimenCodeReservation)
            .filter(
                SpecimenCodeReservation.id == reservation_id,
                SpecimenCodeReservation.project_id == project.id,
                SpecimenCodeReservation.expires_at >= datetime.now(timezone.utc),
            )
            .first()
        )
        if reservation:
            reserved_sequence, reserved_code = reservation.sequence_number, reservation.code

    try:
        specimen = _create_specimen_attempt(
            db, specimen_data, project, entered_by_id,
            reserved_sequence=reserved_sequence, reserved_code=reserved_code,
        )
    except IntegrityError:
        db.rollback()
        if specimen_data.specimen_code:
            raise  # custom code is a duplicate — let the router surface the error
        # Reservation may have gone stale between lookup and insert — fall back
        # to a fresh auto-generated number rather than failing the request.
        specimen = _create_specimen_attempt(db, specimen_data, project, entered_by_id)
        reservation = None

    if reservation:
        db.delete(reservation)
        db.commit()

    return specimen


def _clean_hosts(hosts) -> list[str]:
    """Trim, drop blanks and case-insensitive duplicates, keep entry order."""
    seen, out = set(), []
    for h in hosts or []:
        name = (h or "").strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


def _apply_hosts(specimen: Specimen, hosts) -> None:
    """Set the host list and keep the legacy host_organism column mirroring it."""
    names = _clean_hosts(hosts)
    specimen.host_links = [SpecimenHost(name=n, position=i) for i, n in enumerate(names)]
    specimen.host_organism = "; ".join(names) or None


def update_specimen(
    db: Session, specimen: Specimen, specimen_update: SpecimenUpdate
) -> Specimen:
    update_data = specimen_update.model_dump(
        exclude_unset=True, exclude={"species_associations", "site_ids", "additional_project_ids", "hosts", "host_organism"}
    )

    # When quantity_value changes, preserve how much has been used so the
    # progress bar reflects the new total correctly
    if "quantity_value" in update_data and "quantity_remaining" not in update_data:
        new_qty = update_data["quantity_value"]
        if new_qty is not None and specimen.quantity_value is not None and specimen.quantity_remaining is not None:
            amount_used = specimen.quantity_value - specimen.quantity_remaining
            update_data["quantity_remaining"] = max(0.0, new_qty - amount_used)
        elif new_qty is not None:
            update_data["quantity_remaining"] = new_qty

    identity_changed = (
        update_data.get("specimen_code", specimen.specimen_code) != specimen.specimen_code
        or update_data.get("project_id", specimen.project_id) != specimen.project_id
    )
    for field, value in update_data.items():
        setattr(specimen, field, value)

    # Keep the sequence number in step with the code, otherwise the old number
    # stays reserved and blocks reusing it.
    if identity_changed:
        project = db.get(Project, specimen.project_id)
        if project:
            specimen.sequence_number = _sequence_for_code(db, project, specimen.specimen_code)

    if specimen_update.hosts is not None:
        _apply_hosts(specimen, specimen_update.hosts)
    elif "host_organism" in specimen_update.model_fields_set:
        _apply_hosts(specimen, [specimen_update.host_organism])

    if specimen_update.site_ids is not None:
        site_objs = db.query(Site).filter(Site.id.in_(specimen_update.site_ids)).all()
        specimen.sites = site_objs
        specimen.site_id = site_objs[0].id if site_objs else None

    if specimen_update.additional_project_ids is not None:
        additional_project_objs = (
            db.query(Project).filter(Project.id.in_(specimen_update.additional_project_ids)).all()
            if specimen_update.additional_project_ids else []
        )
        specimen.additional_projects = additional_project_objs

    if specimen_update.species_associations is not None:
        for assoc in specimen.species_associations:
            db.delete(assoc)
        db.flush()
        for assoc in specimen_update.species_associations:
            db_assoc = SpecimenSpecies(
                specimen_id=specimen.id,
                species_id=assoc.species_id,
                specimen_count=assoc.specimen_count,
                life_stage=assoc.life_stage,
                sex=assoc.sex,
                confidence=assoc.confidence,
            )
            db.add(db_assoc)

    db.commit()
    db.refresh(specimen)
    return specimen


def delete_specimen(db: Session, specimen: Specimen):
    db.delete(specimen)
    db.commit()


def get_specimens_for_export(
    db: Session,
    project_id=None,
    collector_id=None,
    species_id=None,
    site_id=None,
    confidence=None,
    life_stage=None,
    sex=None,
    date_from=None,
    date_to=None,
    search=None,
    genus=None,
    family=None,
    order_name=None,
) -> List[Specimen]:
    query = _build_base_query(
        db,
        genus=genus,
        family=family,
        order_name=order_name,
        project_id=project_id,
        collector_id=collector_id,
        species_id=species_id,
        site_id=site_id,
        confidence=confidence,
        life_stage=life_stage,
        sex=sex,
        date_from=date_from,
        date_to=date_to,
        search=search,
    )
    query = query.options(joinedload(Specimen.usage_log), joinedload(Specimen.additional_projects))
    return query.all()
