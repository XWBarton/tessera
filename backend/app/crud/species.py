from sqlalchemy import func
from sqlalchemy.orm import Session
from ..models.species import Species
from ..models.specimen_species import SpecimenSpecies
from ..schemas.species import SpeciesCreate, SpeciesUpdate
from typing import Optional, List


def get_species(db: Session, species_id: int) -> Optional[Species]:
    return db.query(Species).filter(Species.id == species_id).first()


def get_species_by_name(db: Session, scientific_name: str) -> Optional[Species]:
    return db.query(Species).filter(Species.scientific_name == scientific_name).first()


def guess_taxon_fields(name: str) -> dict:
    """Best-guess rank/genus for a bare name: 'Ixodes sp.' is a genus-level entry,
    'Ixodes holocyclus' a species in genus Ixodes. Anything else is left for a person to fill in."""
    name = name.strip()
    words = name.split()
    if len(words) == 2 and words[1].lower() in ("sp", "sp.", "spp", "spp."):
        if words[0].lower().endswith(("idae", "aceae")):
            return {"rank": "family", "family": words[0]}
        return {"rank": "genus", "genus": words[0]}
    if len(words) >= 2 and words[0][:1].isupper() and words[1][:1].islower():
        return {"rank": "species", "genus": words[0]}
    return {"rank": "species"}


RANK_COLUMN = {"genus": Species.genus, "family": Species.family, "order": Species.order_name}


def get_or_create_at_rank(db: Session, rank: str, value: str) -> Optional[Species]:
    """The genus/family/order-level taxon ("Ixodes sp.") for a group already in the taxa table,
    created on first use with the higher ranks copied from an existing member.
    Returns None if no taxon belongs to that group."""
    col = RANK_COLUMN[rank]
    value = value.strip()
    existing = db.query(Species).filter(Species.rank == rank, func.lower(col) == value.lower()).first()
    if existing:
        return existing
    ref = db.query(Species).filter(func.lower(col) == value.lower()).first()
    if not ref:
        return None
    name = f"{getattr(ref, 'order_name' if rank == 'order' else rank)} sp."
    by_name = db.query(Species).filter(func.lower(Species.scientific_name) == name.lower()).first()
    if by_name:
        return by_name
    sp = Species(
        scientific_name=name,
        rank=rank,
        genus=ref.genus if rank == "genus" else None,
        family=ref.family if rank in ("genus", "family") else None,
        order_name=ref.order_name,
    )
    db.add(sp)
    db.commit()
    db.refresh(sp)
    return sp


def get_or_create_species_by_name(db: Session, name: str) -> tuple[Species, bool]:
    """Find a taxon by exact (case-insensitive) name, or add it with guessed rank.
    Flushes but does not commit. Returns (species, created)."""
    name = name.strip()
    existing = db.query(Species).filter(func.lower(Species.scientific_name) == name.lower()).first()
    if existing:
        return existing, False
    sp = Species(scientific_name=name, **guess_taxon_fields(name))
    db.add(sp)
    db.flush()
    return sp, True


def _order(db: Session, query, sort: str):
    """'usage' puts the taxa recorded on the most tubes first (ties alphabetical), so the
    ones most likely to be picked again are at the top; 'name' is plain alphabetical."""
    if sort == "usage":
        uses = (
            db.query(SpecimenSpecies.species_id.label("sid"), func.count().label("n"))
            .group_by(SpecimenSpecies.species_id)
            .subquery()
        )
        query = query.outerjoin(uses, uses.c.sid == Species.id)
        return query.order_by(func.coalesce(uses.c.n, 0).desc(), Species.scientific_name)
    return query.order_by(Species.scientific_name)


def search_species(db: Session, q: str = "", skip: int = 0, limit: int = 20, sort: str = "name") -> List[Species]:
    query = db.query(Species)
    if q:
        like = f"%{q}%"
        query = query.filter(
            Species.scientific_name.ilike(like) |
            Species.common_name.ilike(like) |
            Species.genus.ilike(like) |
            Species.family.ilike(like) |
            Species.order_name.ilike(like)
        )
    return _order(db, query, sort).offset(skip).limit(limit).all()


def get_all_species(db: Session, skip: int = 0, limit: int = 100, sort: str = "name") -> List[Species]:
    return _order(db, db.query(Species), sort).offset(skip).limit(limit).all()


def count_species(db: Session) -> int:
    return db.query(Species).count()


def create_species(db: Session, species: SpeciesCreate) -> Species:
    db_species = Species(**species.model_dump())
    db.add(db_species)
    db.commit()
    db.refresh(db_species)
    return db_species


def update_species(db: Session, species: Species, species_update: SpeciesUpdate) -> Species:
    update_data = species_update.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(species, field, value)
    db.commit()
    db.refresh(species)
    return species


def delete_species(db: Session, species: Species):
    db.delete(species)
    db.commit()


def bulk_create_species(db: Session, rows: list[dict]) -> dict:
    created = 0
    skipped = 0
    errors = []

    for i, row in enumerate(rows, start=1):
        scientific_name = (row.get("scientific_name") or "").strip()
        if not scientific_name:
            errors.append(f"Row {i}: missing scientific_name")
            continue
        if get_species_by_name(db, scientific_name):
            skipped += 1
            continue
        try:
            db_species = Species(
                scientific_name=scientific_name,
                common_name=(row.get("common_name") or "").strip() or None,
                genus=(row.get("genus") or "").strip() or None,
                family=(row.get("family") or "").strip() or None,
                order_name=(row.get("order_name") or "").strip() or None,
                taxon_id=(row.get("taxon_id") or "").strip() or None,
                rank=r if (r := (row.get("rank") or "").strip().lower()) in ("species", "genus", "family", "order") else "species",
                notes=(row.get("notes") or "").strip() or None,
            )
            db.add(db_species)
            db.commit()
            created += 1
        except Exception as e:
            db.rollback()
            errors.append(f"Row {i} ({scientific_name}): {str(e)}")

    return {"created": created, "skipped": skipped, "errors": errors}
