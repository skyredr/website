(() => {
  const form = document.querySelector(".application-form");
  const status = document.querySelector("#application-status");
  if (!form || !status) return;

  const submitButton = form.querySelector('button[type="submit"]');
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!submitButton || submitButton.disabled) return;

    submitButton.disabled = true;
    status.hidden = false;
    status.dataset.state = "pending";
    status.textContent = "Submitting your application...";

    try {
      const payload = Object.fromEntries(new FormData(form).entries());
      const response = await fetch(form.action, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": payload.csrf_token,
        },
        body: JSON.stringify(payload),
      });
      let result = {};
      try {
        result = await response.json();
      } catch {
        result = {};
      }
      if (!response.ok) {
        status.dataset.state = "error";
        status.textContent = result.error || "We couldn't submit your application. Please try again.";
        return;
      }

      status.dataset.state = "success";
      status.textContent = result.message || "Your application was sent to the club. Thanks for applying!";
    } catch {
      status.dataset.state = "error";
      status.textContent = "We couldn't submit your application. Please check your connection and try again.";
    } finally {
      submitButton.disabled = false;
    }
  });
})();
