(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.LocalityLabels = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  function locality(city, county) {
    return [city, county].filter(Boolean).join(", ");
  }

  return { locality };
});
