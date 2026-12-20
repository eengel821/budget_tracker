# Settings

The Settings page (`/settings`) provides a central place for less-frequent
configuration and maintenance tasks. It links to:

- **Categories & Budgets** — the existing `/budget/manage` page for category
  definitions, budget amounts, and income/savings flags. This remains available
  from the Budget page as well.
- **Exclusion Keywords** — edit `exclude_keywords.json`, one keyword per line.
  Matching is case-insensitive and changes apply only to future imports.
  Existing transactions are not re-evaluated.
- **ML Training Data** — search and filter labeled transaction examples used
  by the ML model. Editing a learning category does not change the transaction's
  budget category, and a changed or removed label requests a background model retrain.
  Excluded transactions and split children are not shown because they are not
  used for ML training. Categories need at least three examples to contribute
  to model training.
- **Database Backups** — view existing backups, create a manual backup, or
  restore a selected backup. A restore creates a safety backup and requires
  confirmation. Restart the app after restoring.

The category and configuration settings are local to the machine. Keep copies
of important configuration files when moving the app to another computer.
