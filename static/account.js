(() => {
  const form = document.querySelector("[data-account-form]");
  const status = document.querySelector(".account-status");
  if (!form || !status) return;

  const submitButton = form.querySelector('button[type="submit"]');
  const password = form.elements.namedItem("password");
  const confirmPassword = form.elements.namedItem("confirm_password");

  const validatePasswordMatch = () => {
    if (confirmPassword) {
      confirmPassword.setCustomValidity(
        confirmPassword.value && password.value !== confirmPassword.value
          ? "Passwords do not match."
          : "",
      );
    }
  };

  if (password && confirmPassword) {
    password.addEventListener("input", validatePasswordMatch);
    confirmPassword.addEventListener("input", validatePasswordMatch);
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    validatePasswordMatch();
    if (!form.reportValidity() || !submitButton || submitButton.disabled) return;

    submitButton.disabled = true;
    status.hidden = false;
    status.dataset.state = "pending";
    status.textContent = form.dataset.accountForm === "signup"
      ? "Creating your account..."
      : "Signing you in...";

    try {
      const payload = Object.fromEntries(new FormData(form).entries());
      const response = await fetch(form.dataset.apiUrl || form.action, {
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
        status.textContent = result.error || "We couldn't complete that request. Please try again.";
        return;
      }

      status.dataset.state = "success";
      status.textContent = result.message || "Your request was successful.";
      if (form.dataset.accountForm === "signin" && result.redirect_url) {
        window.location.assign(result.redirect_url);
      }
    } catch {
      status.dataset.state = "error";
      status.textContent = "We couldn't connect. Check your connection and try again.";
    } finally {
      submitButton.disabled = false;
    }
  });
})();
