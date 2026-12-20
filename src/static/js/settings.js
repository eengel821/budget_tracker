"use strict";

const exclusionSaveButton = document.getElementById("save-exclusions");
if (exclusionSaveButton) {
    exclusionSaveButton.addEventListener("click", async () => {
        const message = document.getElementById("exclusion-message");
        exclusionSaveButton.disabled = true;
        message.className = "mt-3 text-muted";
        message.textContent = "Saving…";

        const excludeKeywords = document.getElementById("exclusion-keywords").value
            .split(/\r?\n/)
            .map(keyword => keyword.trim())
            .filter(Boolean);
        try {
            const response = await fetch("/api/settings/exclusion-keywords", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ exclude_keywords: excludeKeywords }),
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.detail || "Unable to save exclusion keywords.");
            message.className = "mt-3 text-success";
            message.textContent = `Saved ${data.exclude_keywords.length} exclusion keyword(s). They will apply to future imports.`;
        } catch (error) {
            message.className = "mt-3 text-danger";
            message.textContent = error.message;
        } finally {
            exclusionSaveButton.disabled = false;
        }
    });
}

document.querySelectorAll(".training-label").forEach(select => {
    select.addEventListener("change", async () => {
        const previousCategoryId = select.dataset.currentCategoryId;
        const message = select.nextElementSibling;
        select.disabled = true;
        message.className = "training-row-message text-muted";
        message.textContent = "Saving and requesting model retrain…";
        try {
            const response = await fetch(
                `/api/settings/training-data/${select.dataset.transactionId}`,
                {
                    method: "PUT",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        learning_category_id: select.value ? Number(select.value) : null,
                    }),
                },
            );
            const data = await response.json();
            if (!response.ok) throw new Error(data.detail || "Unable to update the learning category.");
            select.dataset.currentCategoryId = data.learning_category_id === null
                ? ""
                : String(data.learning_category_id);
            message.className = "training-row-message text-success";
            message.textContent = data.retraining_requested
                ? data.learning_category_id === null
                    ? "Removed from training data; model retrain requested."
                    : "Saved; model retrain requested."
                : "No change.";
            if (data.retraining_requested) {
                window.setTimeout(() => window.location.reload(), 1200);
            }
        } catch (error) {
            select.value = previousCategoryId;
            message.className = "training-row-message text-danger";
            message.textContent = error.message;
        } finally {
            select.disabled = false;
        }
    });
});
