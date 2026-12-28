(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.ClockFormat = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const TZ_RE = /(?:Z|[+-]\d{2}:?\d{2})$/;

  function formatDigits(iso) {
    if (!iso) return "------";
    const value = String(iso);
    const normalized = TZ_RE.test(value) ? value : `${value}Z`;
    const timestamp = new Date(normalized);
    if (Number.isNaN(timestamp.getTime())) return "------";
    return [
      String(timestamp.getHours()).padStart(2, "0"),
      String(timestamp.getMinutes()).padStart(2, "0"),
      String(timestamp.getSeconds()).padStart(2, "0")
    ].join("");
  }

  return { formatDigits };
});
