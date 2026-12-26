(() => {
  const dialog = document.querySelector("#event-editor");
  const form = document.querySelector("#event-editor-form");
  const errorMessage = dialog?.querySelector("[data-event-error]");
  const title = dialog?.querySelector("#event-editor-title");
  const submitButton = form?.querySelector('button[type="submit"]');
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;

  if (!dialog || !form || !errorMessage || !title || !submitButton) {
    return;
  }

  const showError = (message) => {
    errorMessage.textContent = message;
    errorMessage.hidden = false;
  };

  const clearError = () => {
    errorMessage.textContent = "";
    errorMessage.hidden = true;
  };

  const readResponse = async (response) => {
    let result = {};
    try {
      result = await response.json();
    } catch {
      result = {};
    }
    if (!response.ok) {
      throw new Error(result.error || `Request failed (${response.status}).`);
    }
    return result;
  };

  const openForAdd = () => {
    form.reset();
    form.dataset.eventId = "";
    title.textContent = "Add Meet / Montage";
    submitButton.textContent = "SAVE EVENT";
    form.elements.day.value = "FRI";
    form.elements.time.value = "20:30";
    form.elements.icon.value = "↗";
    clearError();
    dialog.showModal();
  };

  const openForEdit = async (eventId) => {
    clearError();
    try {
      const events = await readResponse(await fetch("/api/events"));
      const event = events.find((item) => item.id === eventId);
      if (!event) {
        throw new Error("This event could not be found. Refresh and try again.");
      }

      form.dataset.eventId = event.id;
      form.elements.category.value = event.category;
      form.elements.icon.value = event.icon;
      form.elements.day.value = event.day;
      form.elements.time.value = event.time;
      form.elements.title.value = event.title;
      form.elements.location.value = event.location;
      form.elements.description.value = event.description;
      title.textContent = "Edit Meet / Montage";
      submitButton.textContent = "SAVE CHANGES";
      dialog.showModal();
    } catch (error) {
      window.alert(error.message);
    }
  };

  document.querySelector("[data-event-add]")?.addEventListener("click", openForAdd);
  dialog.querySelectorAll("[data-event-close]").forEach((button) => {
    button.addEventListener("click", () => dialog.close());
  });

  document.querySelectorAll("[data-event-edit]").forEach((button) => {
    button.addEventListener("click", () => {
      openForEdit(button.dataset.eventEdit);
    });
  });

  document.querySelectorAll("[data-event-delete]").forEach((button) => {
    button.addEventListener("click", async () => {
      const eventId = button.dataset.eventDelete;
      if (!window.confirm("Delete this event and its RSVPs?")) {
        return;
      }
      try {
        await readResponse(
          await fetch(`/api/events/${encodeURIComponent(eventId)}`, {
            method: "DELETE",
            headers: { "X-CSRF-Token": csrfToken },
          }),
        );
        window.location.reload();
      } catch (error) {
        window.alert(error.message);
      }
    });
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    clearError();
    submitButton.disabled = true;
    const eventId = form.dataset.eventId;
    const payload = Object.fromEntries(new FormData(form).entries());

    try {
      await readResponse(
        await fetch(
          eventId ? `/api/events/${encodeURIComponent(eventId)}` : "/api/events",
          {
            method: eventId ? "PUT" : "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRF-Token": csrfToken,
            },
            body: JSON.stringify(payload),
          },
        ),
      );
      window.location.reload();
    } catch (error) {
      showError(error.message);
    } finally {
      submitButton.disabled = false;
    }
  });
})();
