"""Tests for the settings pages and local configuration APIs."""

import json
from datetime import date

import pytest
import routers.settings as settings
from models import Transaction


def configure_exclusion_files(monkeypatch, tmp_path):
    example_path = tmp_path / "exclude_keywords.example.json"
    active_path = tmp_path / "exclude_keywords.json"
    example_path.write_text(
        json.dumps({
            "description": "Test exclusions",
            "exclude_keywords": ["PAYMENT"],
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "EXCLUSION_RULES_PATH", active_path)
    monkeypatch.setattr(settings, "EXCLUSION_EXAMPLE_PATH", example_path)
    monkeypatch.setattr(settings, "PROJECT_ROOT", tmp_path)
    return active_path


class TestSettingsPages:
    def test_settings_home_links_to_management_pages(self, client):
        response = client.get("/settings")

        assert response.status_code == 200
        assert "/budget/manage" in response.text
        assert "/settings/exclusion-keywords" in response.text
        assert "/settings/training-data" in response.text
        assert "/settings/backups" in response.text
        assert 'href="/settings"' in response.text

    def test_existing_budget_manager_remains_accessible_from_settings(self, client, db, seed):
        response = client.get("/budget/manage")

        assert response.status_code == 200

    def test_exclusion_page_loads_example_configuration(self, client, monkeypatch, tmp_path):
        configure_exclusion_files(monkeypatch, tmp_path)

        response = client.get("/settings/exclusion-keywords")

        assert response.status_code == 200
        assert "PAYMENT" in response.text
        assert "future imports" in response.text

    def test_backup_page_renders_empty_backup_list(self, client, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "BACKUP_DIRECTORY", tmp_path / "backups")

        response = client.get("/settings/backups")

        assert response.status_code == 200
        assert "No backups found." in response.text


class TestExclusionKeywordApi:
    def test_get_rules_uses_example_when_local_file_is_missing(
        self, client, monkeypatch, tmp_path
    ):
        configure_exclusion_files(monkeypatch, tmp_path)

        response = client.get("/api/settings/exclusion-keywords")

        assert response.status_code == 200
        assert response.json()["exclude_keywords"] == ["PAYMENT"]

    def test_update_rules_saves_clean_keywords_to_local_file(
        self, client, monkeypatch, tmp_path
    ):
        active_path = configure_exclusion_files(monkeypatch, tmp_path)

        response = client.put(
            "/api/settings/exclusion-keywords",
            json={"exclude_keywords": ["  Card Payment ", "", "BANK TRANSFER"]},
        )

        assert response.status_code == 200
        assert response.json()["exclude_keywords"] == ["Card Payment", "BANK TRANSFER"]
        saved = json.loads(active_path.read_text(encoding="utf-8"))
        assert saved == {
            "description": "Test exclusions",
            "exclude_keywords": ["Card Payment", "BANK TRANSFER"],
        }

    @pytest.mark.parametrize(
        "keywords",
        [["PAYMENT", " payment "]],
    )
    def test_update_rules_rejects_invalid_keywords(
        self, client, monkeypatch, tmp_path, keywords
    ):
        configure_exclusion_files(monkeypatch, tmp_path)

        response = client.put(
            "/api/settings/exclusion-keywords",
            json={"exclude_keywords": keywords},
        )

        assert response.status_code == 422

    def test_update_rules_ignores_blank_lines(self, client, monkeypatch, tmp_path):
        configure_exclusion_files(monkeypatch, tmp_path)

        response = client.put(
            "/api/settings/exclusion-keywords",
            json={"exclude_keywords": ["", "  ", "PAYMENT"]},
        )

        assert response.status_code == 200
        assert response.json()["exclude_keywords"] == ["PAYMENT"]


class TestTrainingDataEditor:
    def test_training_page_sorts_filtered_examples_across_requested_order(
        self, client, db, seed
    ):
        transactions = [
            Transaction(
                date=date(2025, 3, 15),
                amount=-1,
                description="SORT TARGET A",
                learning_category_id=seed["dining"].id,
            ),
            Transaction(
                date=date(2025, 3, 16),
                amount=-3,
                description="SORT TARGET B",
                learning_category_id=seed["dining"].id,
            ),
            Transaction(
                date=date(2025, 3, 17),
                amount=2,
                description="SORT TARGET C",
                learning_category_id=seed["dining"].id,
            ),
        ]
        db.add_all(transactions)
        db.commit()

        response = client.get(
            "/settings/training-data",
            params={
                "search": "SORT TARGET",
                "sort_by": "amount",
                "sort_dir": "asc",
            },
        )

        assert response.status_code == 200
        text = response.text
        assert text.index("SORT TARGET B") < text.index("SORT TARGET A")
        assert text.index("SORT TARGET A") < text.index("SORT TARGET C")
        assert 'aria-sort="ascending"' in text
        assert "sort_by=amount&amp;sort_dir=desc" in text
        assert "search=SORT" in text

    def test_training_page_lists_only_labeled_nonexcluded_parent_transactions(
        self, client, db, seed
    ):
        active = Transaction(
            date=date(2025, 3, 15),
            amount=-12,
            description="ACTIVE EXAMPLE",
            category_id=seed["groceries"].id,
            learning_category_id=seed["dining"].id,
        )
        split_parent = Transaction(
            date=date(2025, 3, 17),
            amount=-18,
            description="SPLIT PARENT EXAMPLE",
            category_id=seed["groceries"].id,
            learning_category_id=seed["dining"].id,
            is_split=True,
        )
        db.add(split_parent)
        db.flush()
        excluded = Transaction(
            date=date(2025, 3, 16),
            amount=-15,
            description="EXCLUDED EXAMPLE",
            category_id=seed["groceries"].id,
            learning_category_id=seed["dining"].id,
            excluded=True,
        )
        split_child = Transaction(
            date=date(2025, 3, 18),
            amount=-8,
            description="SPLIT CHILD EXAMPLE",
            category_id=seed["groceries"].id,
            learning_category_id=seed["dining"].id,
            parent_id=split_parent.id,
        )
        db.add_all([active, excluded, split_child])
        db.commit()

        response = client.get("/settings/training-data")

        assert response.status_code == 200
        assert "ACTIVE EXAMPLE" in response.text
        assert "EXCLUDED EXAMPLE" not in response.text
        assert "SPLIT CHILD EXAMPLE" not in response.text
        assert "Budget category" in response.text

    def test_update_training_label_preserves_budget_category_and_requests_retrain(
        self, client, db, api_seed, monkeypatch
    ):
        transaction = api_seed["txn"]
        transaction.category_id = api_seed["groceries"].id
        transaction.learning_category_id = api_seed["groceries"].id
        db.commit()
        retrains = []
        monkeypatch.setattr(settings, "retrain_model", lambda session: retrains.append(session))

        response = client.put(
            f"/api/settings/training-data/{transaction.id}",
            json={"learning_category_id": api_seed["dining"].id},
        )

        assert response.status_code == 200
        db.refresh(transaction)
        assert transaction.category_id == api_seed["groceries"].id
        assert transaction.learning_category_id == api_seed["dining"].id
        assert response.json()["retraining_requested"] is True
        assert retrains == [db]

    def test_update_training_label_rejects_excluded_transaction(
        self, client, db, api_seed
    ):
        transaction = api_seed["txn"]
        transaction.learning_category_id = api_seed["groceries"].id
        transaction.excluded = True
        db.commit()

        response = client.put(
            f"/api/settings/training-data/{transaction.id}",
            json={"learning_category_id": api_seed["dining"].id},
        )

        assert response.status_code == 409

    def test_update_training_label_rejects_unknown_category(self, client, db, api_seed):
        transaction = api_seed["txn"]
        transaction.learning_category_id = api_seed["groceries"].id
        db.commit()

        response = client.put(
            f"/api/settings/training-data/{transaction.id}",
            json={"learning_category_id": 99999},
        )

        assert response.status_code == 404

    def test_training_label_can_be_removed_without_changing_budget_category(
        self, client, db, api_seed, monkeypatch
    ):
        transaction = api_seed["txn"]
        transaction.category_id = api_seed["groceries"].id
        transaction.learning_category_id = api_seed["dining"].id
        db.commit()
        retrains = []
        monkeypatch.setattr(settings, "retrain_model", lambda session: retrains.append(session))

        response = client.put(
            f"/api/settings/training-data/{transaction.id}",
            json={"learning_category_id": None},
        )

        assert response.status_code == 200
        db.refresh(transaction)
        assert transaction.category_id == api_seed["groceries"].id
        assert transaction.learning_category_id is None
        assert response.json()["retraining_requested"] is True
        assert retrains == [db]


class TestBackupManagement:
    def test_create_backup_invokes_existing_utility(self, client, monkeypatch):
        calls = []

        class Result:
            returncode = 0
            stdout = "Backup created: budget_20261014_120000.db\n"
            stderr = ""

        def fake_run(*args, **kwargs):
            calls.append(args)
            return Result()

        monkeypatch.setattr(settings.subprocess, "run", fake_run)

        response = client.post("/settings/backups/create", follow_redirects=False)

        assert response.status_code == 303
        assert "Backup+created" in response.headers["location"]
        assert calls

    def test_restore_rejects_path_traversal(self, client):
        response = client.post(
            "/settings/backups/restore",
            data={"filename": "..\\budget.db"},
        )

        assert response.status_code == 400

    def test_restore_uses_existing_utility_after_valid_selection(
        self, client, monkeypatch, tmp_path
    ):
        backup_directory = tmp_path / "backups"
        backup_directory.mkdir()
        (backup_directory / "budget_test.db").write_bytes(b"backup")
        monkeypatch.setattr(settings, "BACKUP_DIRECTORY", backup_directory)

        class Result:
            returncode = 0
            stdout = "Safety backup created: safety.db\nRestored: budget_test.db\n"
            stderr = ""

        calls = []

        def fake_run(*args, **kwargs):
            calls.append((args, kwargs))
            return Result()

        monkeypatch.setattr(settings.subprocess, "run", fake_run)

        response = client.post(
            "/settings/backups/restore",
            data={"filename": "budget_test.db"},
            follow_redirects=False,
        )

        assert response.status_code == 303
        assert "Restart+the+app" in response.headers["location"]
        assert calls[0][0][0][-2:] == ["--restore", "budget_test.db"]
