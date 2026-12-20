"""Settings pages and configuration endpoints."""

import json
import logging
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus

from categorizer import ML_MIN_EXAMPLES_PER_CATEGORY, retrain_model
from database import get_db
from deps import src_path, templates
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from models import Category, Transaction
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
router = APIRouter()
PROJECT_ROOT = src_path.parent
EXCLUSION_RULES_PATH = PROJECT_ROOT / "exclude_keywords.json"
EXCLUSION_EXAMPLE_PATH = PROJECT_ROOT / "exclude_keywords.example.json"
BACKUP_SCRIPT_PATH = PROJECT_ROOT / "scripts" / "backup_db.py"
BACKUP_DIRECTORY = PROJECT_ROOT / "backups"


class ExclusionRulesUpdate(BaseModel):
    """Replacement exclusion keyword list."""

    exclude_keywords: list[str]


class TrainingLabelUpdate(BaseModel):
    """A training label update independent of the budget category."""

    learning_category_id: int | None


def _read_exclusion_rules() -> dict:
    config_path = (
        EXCLUSION_RULES_PATH
        if EXCLUSION_RULES_PATH.exists()
        else EXCLUSION_EXAMPLE_PATH
    )
    try:
        with config_path.open(encoding="utf-8") as config_file:
            data = json.load(config_file)
    except (OSError, json.JSONDecodeError) as exc:
        logger.exception("Unable to read exclusion rules from %s", config_path)
        raise HTTPException(
            status_code=500,
            detail="Unable to read the exclusion keyword configuration.",
        ) from exc

    if not isinstance(data, dict):
        logger.error("Invalid exclusion keyword configuration in %s", config_path)
        raise HTTPException(
            status_code=500,
            detail="The exclusion keyword configuration has an invalid format.",
        )
    keywords = data.get("exclude_keywords")
    if not isinstance(keywords, list) or not all(isinstance(value, str) for value in keywords):
        logger.error("Invalid exclusion keyword configuration in %s", config_path)
        raise HTTPException(
            status_code=500,
            detail="The exclusion keyword configuration has an invalid format.",
        )
    return {
        "description": data.get("description", ""),
        "exclude_keywords": keywords,
    }


def _write_exclusion_rules(keywords: list[str]) -> None:
    existing = _read_exclusion_rules()
    config = {
        "description": existing["description"],
        "exclude_keywords": keywords,
    }
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=PROJECT_ROOT,
            prefix=".exclude_keywords.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(config, temporary_file, indent=4)
            temporary_file.write("\n")
        os.replace(temporary_path, EXCLUSION_RULES_PATH)
    except OSError as exc:
        logger.exception("Unable to save exclusion rules to %s", EXCLUSION_RULES_PATH)
        raise HTTPException(
            status_code=500,
            detail="Unable to save the exclusion keyword configuration.",
        ) from exc
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


@router.get("/settings")
def settings_home(request: Request):
    """Render the settings landing page."""
    return templates.TemplateResponse(request, "settings.html", {
        "active_page": "settings",
    })


@router.get("/settings/exclusion-keywords")
def exclusion_keywords_page(request: Request):
    """Render the exclusion keyword editor."""
    rules = _read_exclusion_rules()
    return templates.TemplateResponse(request, "settings_exclusions.html", {
        "active_page": "settings",
        "exclude_keywords": rules["exclude_keywords"],
    })


@router.get("/api/settings/exclusion-keywords")
def get_exclusion_keywords():
    """Return the active exclusion keyword configuration."""
    return _read_exclusion_rules()


@router.put("/api/settings/exclusion-keywords")
def update_exclusion_keywords(body: ExclusionRulesUpdate):
    """Replace exclusion keywords for future imports."""
    keywords: list[str] = []
    seen: set[str] = set()
    for value in body.exclude_keywords:
        keyword = value.strip()
        normalized = keyword.casefold()
        if not keyword:
            continue
        if len(keyword) > 100:
            raise HTTPException(status_code=422, detail="Keywords must be 100 characters or fewer.")
        if normalized in seen:
            raise HTTPException(status_code=422, detail=f"Duplicate keyword: {keyword}")
        seen.add(normalized)
        keywords.append(keyword)

    _write_exclusion_rules(keywords)
    return {"exclude_keywords": keywords}


@router.get("/settings/training-data")
def training_data_page(
    request: Request,
    db: Session = Depends(get_db),
    search: str | None = None,
    category_id: int | None = None,
    page: int = 1,
    sort_by: str = "date",
    sort_dir: str = "desc",
):
    """Render editable, active ML training examples."""
    page = max(page, 1)
    sortable_columns = {
        "date": Transaction.date,
        "description": func.lower(Transaction.description),
        "category": func.lower(
            select(Category.name)
            .where(Category.id == Transaction.category_id)
            .scalar_subquery()
        ),
        "amount": Transaction.amount,
        "learning_category": func.lower(
            select(Category.name)
            .where(Category.id == Transaction.learning_category_id)
            .scalar_subquery()
        ),
    }
    if sort_by not in sortable_columns:
        sort_by = "date"
        sort_dir = "desc"
    if sort_dir not in {"asc", "desc"}:
        sort_dir = "desc"

    counts = dict(
        db.query(Transaction.learning_category_id, func.count(Transaction.id))
        .filter(
            Transaction.learning_category_id.is_not(None),
            Transaction.excluded == False,  # noqa: E712
            Transaction.parent_id.is_(None),
        )
        .group_by(Transaction.learning_category_id)
        .all()
    )
    query = db.query(Transaction).filter(
        Transaction.learning_category_id.is_not(None),
        Transaction.excluded == False,  # noqa: E712
        Transaction.parent_id.is_(None),
    )
    if search:
        query = query.filter(Transaction.description.ilike(f"%{search.strip()}%"))
    if category_id:
        query = query.filter(Transaction.learning_category_id == category_id)

    total_count = query.count()
    page_size = 100
    sort_column = sortable_columns[sort_by]
    ordering = sort_column.asc() if sort_dir == "asc" else sort_column.desc()
    id_ordering = Transaction.id.asc() if sort_dir == "asc" else Transaction.id.desc()
    transactions = (
        query.order_by(ordering.nullslast(), id_ordering)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    categories = db.query(Category).order_by(Category.name).all()
    training_categories = [
        {
            "category": category,
            "example_count": counts.get(category.id, 0),
            "used_by_model": counts.get(category.id, 0) >= ML_MIN_EXAMPLES_PER_CATEGORY,
        }
        for category in categories
        if counts.get(category.id, 0)
    ]
    categories_ready = sum(
        category["used_by_model"] for category in training_categories
    )
    return templates.TemplateResponse(request, "settings_training.html", {
        "active_page": "settings",
        "transactions": transactions,
        "categories": categories,
        "training_categories": training_categories,
        "search": search or "",
        "selected_category_id": category_id,
        "page": page,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
        "page_size": page_size,
        "total_count": total_count,
        "has_previous": page > 1,
        "has_next": page * page_size < total_count,
        "minimum_examples": ML_MIN_EXAMPLES_PER_CATEGORY,
        "categories_ready": categories_ready,
        "model_can_train": categories_ready >= 2,
    })


@router.put("/api/settings/training-data/{transaction_id}")
def update_training_label(
    transaction_id: int,
    body: TrainingLabelUpdate,
    db: Session = Depends(get_db),
):
    """Update an ML label without changing the budget category."""
    transaction = db.query(Transaction).filter(Transaction.id == transaction_id).first()
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction not found.")
    if transaction.excluded or transaction.parent_id is not None:
        raise HTTPException(
            status_code=409,
            detail="Excluded transactions and split children are not ML training examples.",
        )
    if transaction.learning_category_id is None:
        raise HTTPException(
            status_code=409,
            detail="Transaction is not a labeled training example.",
        )

    if body.learning_category_id is not None:
        category = db.query(Category).filter(Category.id == body.learning_category_id).first()
        if category is None:
            raise HTTPException(status_code=404, detail="Learning category not found.")

    changed = transaction.learning_category_id != body.learning_category_id
    transaction.learning_category_id = body.learning_category_id
    db.commit()
    if changed:
        retrain_model(db)
    return {
        "transaction_id": transaction.id,
        "learning_category_id": transaction.learning_category_id,
        "learning_category_name": (
            category.name if body.learning_category_id is not None else None
        ),
        "budget_category_id": transaction.category_id,
        "retraining_requested": changed,
    }


@router.get("/settings/backups")
def backups_page(
    request: Request,
    message: str | None = None,
    error: str | None = None,
):
    """Render available database backups and management actions."""
    backups = []
    if BACKUP_DIRECTORY.exists():
        for backup_path in sorted(
            BACKUP_DIRECTORY.glob("budget_*.db"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        ):
            backups.append({
                "filename": backup_path.name,
                "size": backup_path.stat().st_size,
                "modified": datetime.fromtimestamp(backup_path.stat().st_mtime),
            })
    return templates.TemplateResponse(request, "settings_backups.html", {
        "active_page": "settings",
        "backups": backups,
        "message": message,
        "error": error,
    })


@router.post("/settings/backups/create")
def create_backup():
    """Create a manual database backup using the established backup utility."""
    try:
        result = subprocess.run(
            [sys.executable, str(BACKUP_SCRIPT_PATH)],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        logger.exception("Unable to start the database backup utility.")
        raise HTTPException(
            status_code=500,
            detail="Unable to start the database backup utility.",
        ) from exc
    if result.returncode:
        logger.error("Manual backup failed: %s", result.stderr.strip())
        message = result.stderr.strip() or result.stdout.strip() or "Backup creation failed."
        return RedirectResponse(
            f"/settings/backups?error={quote_plus(message)}",
            status_code=303,
        )
    message = result.stdout.strip().splitlines()[0] if result.stdout.strip() else "Backup created."
    return RedirectResponse(
        f"/settings/backups?message={quote_plus(message)}",
        status_code=303,
    )


@router.post("/settings/backups/restore")
def restore_backup(filename: str = Form(...)):
    """Restore a selected backup after explicit browser confirmation."""
    if (
        Path(filename).name != filename
        or not filename.startswith("budget_")
        or not filename.endswith(".db")
    ):
        raise HTTPException(status_code=400, detail="Invalid backup filename.")
    backup_path = BACKUP_DIRECTORY / filename
    if not backup_path.is_file():
        raise HTTPException(status_code=404, detail="Backup not found.")

    try:
        result = subprocess.run(
            [sys.executable, str(BACKUP_SCRIPT_PATH), "--restore", filename],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        logger.exception("Unable to start the database restore utility.")
        raise HTTPException(
            status_code=500,
            detail="Unable to start the database restore utility.",
        ) from exc
    if result.returncode:
        logger.error("Database restore failed for %s: %s", filename, result.stderr.strip())
        message = result.stderr.strip() or result.stdout.strip() or "Database restore failed."
        return RedirectResponse(
            f"/settings/backups?error={quote_plus(message)}",
            status_code=303,
        )
    return RedirectResponse(
        "/settings/backups?message="
        + quote_plus(f"Restored {filename}. Restart the app to use the restored database."),
        status_code=303,
    )
