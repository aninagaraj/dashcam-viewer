(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.ClockFormat = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const TIME_RE = /T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?Z?$/;

  function formatDigits(iso) {
    if (!iso) return "------";
    const match = TIME_RE.exec(String(iso));
    if (!match) return "------";
    return match[1] + match[2] + match[3];
  }

  return { formatDigits };
});
