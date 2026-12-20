"""
routers/transactions.py — Transaction API routes for Budget Tracker.

Handles CRUD operations on transactions including category assignment,
description/notes editing, deletion, exclusion toggling, and splitting.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from categorizer import confirm_category
from database import get_db
from models import Category, Transaction
from schemas import (
    CategoryAssignment,
    ReviewQueueDeleteRequest,
    SplitRequest,
    TransactionPatch,
)

router = APIRouter()


# ── Shared helper ─────────────────────────────────────────────────────────────

def get_transaction_or_404(db: Session, transaction_id: int) -> Transaction:
    """
    Fetch a Transaction by ID or raise HTTP 404.

    Args:
        db: An active SQLAlchemy database session.
        transaction_id: The primary key of the transaction to fetch.

    Returns:
        The Transaction object if found.

    Raises:
        HTTPException: 404 if the transaction does not exist.
    """
    txn = db.query(Transaction).filter(Transaction.id == transaction_id).first()
    if not txn:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return txn


# ── Read routes ───────────────────────────────────────────────────────────────

@router.get("/api/transactions")
def get_transactions(db: Session = Depends(get_db)):
    """Return all transactions ordered by date descending as JSON."""
    return db.query(Transaction).order_by(Transaction.date.desc()).all()


@router.get("/api/transactions/uncategorized")
def get_uncategorized(db: Session = Depends(get_db)):
    """Return all uncategorized transactions as JSON."""
    return db.query(Transaction).filter(
        Transaction.category_id.is_(None)
    ).order_by(Transaction.date.desc()).all()


# ── Update routes ─────────────────────────────────────────────────────────────

@router.put("/transactions/{transaction_id}/category")
def assign_category(
    transaction_id: int,
    body: CategoryAssignment,
    db: Session = Depends(get_db),
):
    """
    Assign or override the category on a transaction.

    Returns 404 if the transaction or category does not exist.
    """
    transaction = get_transaction_or_404(db, transaction_id)

    budget_category = db.query(Category).filter(Category.id == body.category_id).first()
    if not budget_category:
        raise HTTPException(status_code=404, detail="Category not found")

    if body.learning_category_id is not None:
        learning_category_id = body.learning_category_id
    elif transaction.learning_category_id is not None:
        learning_category_id = transaction.learning_category_id
    elif transaction.category_id is not None:
        learning_category_id = transaction.category_id
    else:
        learning_category_id = budget_category.id
    learning_category = db.query(Category).filter(Category.id == learning_category_id).first()
    if not learning_category:
        raise HTTPException(status_code=404, detail="Learning category not found")

    confirm_category(
        transaction,
        budget_category.id,
        db,
        learning_category_id=learning_category.id,
    )

    return {
        "message":                f"Budget category '{budget_category.name}' assigned",
        "transaction_id":         transaction_id,
        "category_id":            budget_category.id,
        "category_name":          budget_category.name,
        "learning_category_id":   learning_category.id,
        "learning_category_name": learning_category.name,
    }


@router.patch("/api/transactions/{transaction_id}/budget_month")
def set_budget_month(
    transaction_id: int,
    db: Session = Depends(get_db),
    month: str = None,
):
    """
    Set or clear the budget_month override on a transaction.

    When set, the budget page attributes this transaction to the given month
    instead of the transaction's real date. Pass month as YYYY-MM string,
    or omit / pass null to clear the override.

    Returns 400 if the month string is not in YYYY-MM format.
    Returns 404 if the transaction does not exist.
    """
    from datetime import date as date_type
    from fastapi import Body

    transaction = get_transaction_or_404(db, transaction_id)

    if month:
        try:
            year, mo = month.split("-")
            new_budget_month = date_type(int(year), int(mo), 1)
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail="month must be YYYY-MM format")
    else:
        new_budget_month = None

    transaction.budget_month = new_budget_month

    # Propagate budget_month to split children so they also appear in the
    # correct month on the budget page. Children are the actual rows that
    # aggregations.py queries — the parent is excluded from budget totals.
    if transaction.is_split:
        children = db.query(Transaction).filter(
            Transaction.parent_id == transaction_id
        ).all()
        for child in children:
            child.budget_month = new_budget_month

    db.commit()
    return {
        "message":        "Budget month updated",
        "transaction_id": transaction_id,
        "budget_month":   transaction.budget_month.strftime("%Y-%m") if transaction.budget_month else None,
        "children_updated": len(children) if transaction.is_split else 0,
    }


@router.patch("/api/transactions/{transaction_id}")
def patch_transaction(
    transaction_id: int,
    body: TransactionPatch,
    db: Session = Depends(get_db),
):
    """
    Partially update a transaction's description or notes.

    Only fields included in the request body are updated.
    Returns 404 if the transaction does not exist.
    """
    transaction = get_transaction_or_404(db, transaction_id)

    if body.description is not None:
        transaction.description = body.description
    if body.notes is not None:
        transaction.notes = body.notes

    db.commit()
    db.refresh(transaction)

    return {
        "message":        "Transaction updated",
        "transaction_id": transaction_id,
        "description":    transaction.description,
        "notes":          transaction.notes,
    }


@router.put("/api/transactions/{transaction_id}/exclude")
def set_transaction_excluded(
    transaction_id: int,
    db: Session = Depends(get_db),
):
    """
    Mark a transaction as excluded from reports and budget calculations.

    Excluded transactions are hidden on the transactions page by default
    but can still be viewed using the 'show excluded' toggle.
    Returns 404 if the transaction does not exist.
    """
    transaction = get_transaction_or_404(db, transaction_id)
    transaction.excluded = True
    db.commit()
    return {"message": "Transaction excluded", "transaction_id": transaction_id}


@router.put("/api/transactions/{transaction_id}/unexclude")
def set_transaction_unexcluded(
    transaction_id: int,
    db: Session = Depends(get_db),
):
    """
    Re-include a previously excluded transaction in reports.

    Returns 404 if the transaction does not exist.
    """
    transaction = get_transaction_or_404(db, transaction_id)
    transaction.excluded = False
    db.commit()
    return {"message": "Transaction unexcluded", "transaction_id": transaction_id}


# ── Delete routes ─────────────────────────────────────────────────────────────

@router.post("/api/transactions/review-queue/bulk-delete")
def delete_review_queue_transactions(
    body: ReviewQueueDeleteRequest,
    db: Session = Depends(get_db),
):
    """Permanently delete selected transactions that are still awaiting review."""
    transaction_ids = set(body.transaction_ids)
    if not transaction_ids:
        raise HTTPException(status_code=400, detail="Select at least one transaction")

    transactions = db.query(Transaction).filter(
        Transaction.id.in_(transaction_ids),
        Transaction.category_id.is_(None),
        Transaction.excluded.is_(False),
        Transaction.parent_id.is_(None),
        Transaction.is_split.is_(False),
    ).all()
    if {transaction.id for transaction in transactions} != transaction_ids:
        raise HTTPException(
            status_code=409,
            detail="One or more selected transactions are no longer eligible for deletion",
        )

    for transaction in transactions:
        db.delete(transaction)
    db.commit()
    return {"deleted": len(transactions), "transaction_ids": list(transaction_ids)}


@router.delete("/api/transactions/{transaction_id}")
def delete_transaction(
    transaction_id: int,
    db: Session = Depends(get_db),
):
    """
    Permanently delete a transaction by ID.

    Returns 404 if the transaction does not exist.
    """
    transaction = get_transaction_or_404(db, transaction_id)
    db.delete(transaction)
    db.commit()
    return {"message": f"Transaction {transaction_id} deleted"}


# ── Split routes ──────────────────────────────────────────────────────────────

@router.post("/api/transactions/{transaction_id}/split")
def split_transaction(
    transaction_id: int,
    body: SplitRequest,
    db: Session = Depends(get_db),
):
    """
    Split a transaction into multiple child transactions by category and amount.

    Validation rules:
      - At least 2 split lines are required.
      - Sum of abs(child amounts) must equal abs(parent amount).
      - Child amounts must match the sign of the parent.
      - Debit (negative) transactions cannot be split into income categories.
      - Cannot split a child transaction (one that already has a parent_id).

    If the parent is already split, existing children are deleted first (re-split).
    Children are marked excluded=True so they don't double-count in budget totals.
    Returns 404 if the transaction does not exist.
    """
    parent = get_transaction_or_404(db, transaction_id)

    if parent.parent_id is not None:
        raise HTTPException(status_code=400, detail="Cannot split a child transaction")

    if len(body.splits) < 2:
        raise HTTPException(status_code=400, detail="At least 2 split lines are required")

    split_total  = round(sum(abs(s.amount) for s in body.splits), 2)
    parent_total = round(abs(parent.amount), 2)
    if abs(split_total - parent_total) > 0.01:
        raise HTTPException(
            status_code=400,
            detail=f"Split amounts ({split_total}) must equal transaction total ({parent_total})"
        )

    # Validate sign and income-category rules per child
    parent_sign = 1 if parent.amount >= 0 else -1
    for item in body.splits:
        child_sign = 1 if item.amount >= 0 else -1
        if child_sign != parent_sign:
            raise HTTPException(
                status_code=400,
                detail="Child amounts must match the sign of the parent transaction"
            )
        if parent_sign < 0 and item.category_id:
            cat = db.query(Category).filter(Category.id == item.category_id).first()
            if cat and cat.is_income:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot split a debit transaction into income category '{cat.name}'"
                )

    # Re-split: delete existing children first
    if parent.is_split:
        db.query(Transaction).filter(Transaction.parent_id == transaction_id).delete()

    # Create child transactions
    sign = 1 if parent.amount >= 0 else -1
    for item in body.splits:
        db.add(Transaction(
            date=parent.date,
            amount=round(sign * abs(item.amount), 2),
            description=parent.description,
            notes=None,
            excluded=True,
            is_split=False,
            parent_id=parent.id,
            account_id=parent.account_id,
            budget_month=parent.budget_month,
            category_id=item.category_id,
        ))

    parent.is_split = True
    db.commit()
    db.refresh(parent)

    children = db.query(Transaction).filter(Transaction.parent_id == transaction_id).all()
    return {
        "message":   "Transaction split successfully",
        "parent_id": parent.id,
        "is_split":  parent.is_split,
        "splits": [
            {
                "id":            c.id,
                "amount":        c.amount,
                "category_id":   c.category_id,
                "category_name": c.category.name if c.category else None,
            }
            for c in children
        ],
    }


@router.delete("/api/transactions/{transaction_id}/split")
def unsplit_transaction(
    transaction_id: int,
    db: Session = Depends(get_db),
):
    """
    Remove all split children and reset the transaction to unsplit.

    Returns 400 if the transaction is not currently split.
    Returns 404 if the transaction does not exist.
    """
    parent = get_transaction_or_404(db, transaction_id)

    if not parent.is_split:
        raise HTTPException(status_code=400, detail="Transaction is not split")

    deleted = db.query(Transaction).filter(Transaction.parent_id == transaction_id).delete()
    parent.is_split = False
    db.commit()

    return {
        "message":   f"Split removed, {deleted} child transactions deleted",
        "parent_id": parent.id,
        "is_split":  False,
    }