(() => {
  const listings = [...document.querySelectorAll("[data-listing]")];
  const searchInputs = [...document.querySelectorAll("[data-market-search]")];
  const resultsCount = document.querySelector("[data-results-count]");
  const noResults = document.querySelector("[data-no-results]");
  const countrySelect = document.querySelector("[data-country-select]");
  const currencySelect = document.querySelector("[data-currency-select]");
  const otherCountryField = document.querySelector("[data-other-country-field]");
  const otherCountryInput = document.querySelector("[data-other-country-input]");

  const applySearch = (query) => {
    const searchTerm = query.trim().toLowerCase();
    let visibleCount = 0;

    for (const listing of listings) {
      const matches = !searchTerm || listing.dataset.search.toLowerCase().includes(searchTerm);
      listing.hidden = !matches;
      if (matches) visibleCount += 1;
    }

    if (resultsCount) {
      resultsCount.textContent = `${visibleCount} ${visibleCount === 1 ? "listing" : "listings"}`;
    }
    if (noResults) noResults.hidden = visibleCount > 0;
  };

  for (const input of searchInputs) {
    input.addEventListener("input", () => {
      for (const otherInput of searchInputs) {
        if (otherInput !== input) otherInput.value = input.value;
      }
      applySearch(input.value);
    });
  }

  for (const form of document.querySelectorAll("[data-market-search-form]")) {
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      document.querySelector("#market-listings")?.scrollIntoView({ behavior: "smooth" });
      applySearch(searchInputs[0]?.value || "");
    });
  }

  const syncCountryFields = () => {
    const otherSelected = countrySelect?.value === "Other";
    if (otherCountryField) otherCountryField.hidden = !otherSelected;
    if (otherCountryInput) otherCountryInput.required = Boolean(otherSelected);

    const defaultCurrency = countrySelect.selectedOptions[0]?.dataset.defaultCurrency;
    if (
      defaultCurrency
      && [...currencySelect.options].some((option) => option.value === defaultCurrency)
    ) {
      currencySelect.value = defaultCurrency;
    }
  };

  countrySelect?.addEventListener("change", syncCountryFields);
  if (countrySelect) syncCountryFields();

  applySearch("");
})();
