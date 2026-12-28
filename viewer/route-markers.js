(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.RouteMarkers = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const NETWORK_ALIASES = {
    I: "interstate",
    US: "us",
    SR: "state",
    "STATE ROUTE": "state",
    VA: "state",
    MD: "state",
    PA: "state",
    NY: "state",
    NJ: "state",
    DE: "state",
    DC: "state",
    WV: "state",
    NC: "state",
    CT: "state",
    VT: "state",
    KY: "state",
    MA: "state",
    SC: "state",
    TN: "state",
    CR: "county",
    CH: "county",
    T: "county",
    TR: "county",
    "TOWNSHIP ROAD": "county",
    "COUNTY ROAD": "county",
    FR: "forest",
    FS: "forest",
    NF: "forest",
    "FOREST ROUTE": "forest",
    BIA: "bia",
    IR: "bia",
    "INDIAN ROUTE": "bia",
  };
  const STATE_ABBREVIATIONS = {
    ALABAMA: "AL", ALASKA: "AK", ARIZONA: "AZ", ARKANSAS: "AR",
    CALIFORNIA: "CA", COLORADO: "CO", CONNECTICUT: "CT", DELAWARE: "DE",
    "DISTRICT OF COLUMBIA": "DC", FLORIDA: "FL", GEORGIA: "GA", HAWAII: "HI",
    IDAHO: "ID", ILLINOIS: "IL", INDIANA: "IN", IOWA: "IA", KANSAS: "KS",
    KENTUCKY: "KY", LOUISIANA: "LA", MAINE: "ME", MARYLAND: "MD",
    MASSACHUSETTS: "MA", MICHIGAN: "MI", MINNESOTA: "MN", MISSISSIPPI: "MS",
    MISSOURI: "MO", MONTANA: "MT", NEBRASKA: "NE", NEVADA: "NV",
    "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ", "NEW MEXICO": "NM",
    "NEW YORK": "NY", "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND",
    OHIO: "OH", OKLAHOMA: "OK", OREGON: "OR", PENNSYLVANIA: "PA",
    "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC", "SOUTH DAKOTA": "SD",
    TENNESSEE: "TN", TEXAS: "TX", UTAH: "UT", VERMONT: "VT",
    VIRGINIA: "VA", WASHINGTON: "WA", "WEST VIRGINIA": "WV",
    WISCONSIN: "WI", WYOMING: "WY", "PUERTO RICO": "PR",
  };
  for (const abbreviation of new Set(Object.values(STATE_ABBREVIATIONS))) {
    if (!NETWORK_ALIASES[abbreviation]) NETWORK_ALIASES[abbreviation] = "state";
  }
  const NETWORK_TOKENS = [...new Set([
    ...Object.keys(NETWORK_ALIASES),
    ...Object.values(STATE_ABBREVIATIONS)
  ])]
    .sort((left, right) => right.length - left.length)
    .map((value) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
    .join("|");
  const NETWORK_SPLIT = new RegExp(`\\s+(?=(?:${NETWORK_TOKENS})\\s*\\d)`, "i");
  const ROUTE_SLASH_SPLIT = new RegExp(
    `\\s*/\\s*(?=(?:${NETWORK_TOKENS})\\s*\\d)`,
    "i",
  );
  const ROUTE_COMMA_SPLIT = new RegExp(
    `,\\s*(?=(?:${NETWORK_TOKENS})\\b)`,
    "i",
  );
  const STATE_TEMPLATES = {
    VA: "stateVA",
    WV: "stateWV",
    PA: "statePA",
    NY: "stateNY",
    MD: "stateMD",
    DE: "stateDE",
    DC: "stateDC",
  };
  const SPECIAL_ALIASES = new Set([
    "HARP",
    "MCB",
    "BLUE BELT",
    "GREEN BELT",
    "ORANGE BELT",
    "YELLOW BELT",
    "RED BELT",
    "PURPLE BELT",
    "BR",
    "BP",
    "CI",
    "TOLL",
    "TURNPIKE",
    "TPKE",
    "EXPRESS",
    "GCP",
    "GSP",
    "GWMP",
    "FDR",
    "QEW",
    "PATP",
    "HRD",
    "LOSP",
    "RHIC",
  ]);

  function normalizeState(value) {
    const state = String(value || "").trim().toUpperCase();
    return STATE_ABBREVIATIONS[state] || state;
  }

  const TEMPLATE_SPECS = {
    interstate: {
      file: "I-blank.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 390, maxSize: 250, minSize: 118, fill: "#ffffff" },
      qualifier: { x: 300, y: 505, size: 54, fill: "#ffffff" },
    },
    us: {
      file: "US_blank.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 355, maxSize: 248, minSize: 118, fill: "#111111" },
      qualifier: { x: 300, y: 490, size: 54, fill: "#111111" },
    },
    state: {
      file: "state-primary.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 335, maxSize: 205, minSize: 92, fill: "#111111" },
      qualifier: { x: 300, y: 470, size: 54, fill: "#111111" },
    },
    stateSecondary: {
      file: "state-secondary.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 320, maxSize: 180, minSize: 60, fill: "#111111" },
      qualifier: { x: 300, y: 460, size: 48, fill: "#111111" },
    },
    stateVA: {
      file: "Virginia_blank.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 345, maxSize: 280, minSize: 120, fill: "#111111" },
      qualifier: { x: 300, y: 470, size: 54, fill: "#111111" },
    },
    stateVASecondary: {
      file: "Circle_sign_0000_(Virginia)_template.svg",
      viewBox: "0 0 158.75 158.75",
      number: { x: 79.37, y: 79.37, maxSize: 56, minSize: 18, fill: "#111111" },
      qualifier: { x: 79.37, y: 133, size: 13, fill: "#111111" },
    },
    stateWV: {
      file: "state-wv.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 350, maxSize: 240, minSize: 96, fill: "#111111" },
      qualifier: { x: 300, y: 480, size: 52, fill: "#111111" },
    },
    statePA: {
      file: "state-pa.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 350, maxSize: 250, minSize: 100, fill: "#111111" },
      qualifier: { x: 300, y: 480, size: 52, fill: "#111111" },
    },
    stateNY: {
      file: "state-ny.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 350, maxSize: 250, minSize: 100, fill: "#111111" },
      qualifier: { x: 300, y: 480, size: 52, fill: "#111111" },
    },
    stateMD: {
      file: "state-md.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 400, maxSize: 230, minSize: 90, fill: "#111111" },
      qualifier: { x: 300, y: 510, size: 50, fill: "#111111" },
    },
    stateDE: {
      file: "state-de.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 320, maxSize: 220, minSize: 90, fill: "#111111" },
      qualifier: { x: 300, y: 460, size: 50, fill: "#111111" },
    },
    stateDC: {
      file: "state-dc.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 385, maxSize: 190, minSize: 74, fill: "#111111" },
      qualifier: { x: 300, y: 490, size: 46, fill: "#111111" },
    },
    county: {
      file: "county.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 320, maxSize: 188, minSize: 64, fill: "#155196" },
      qualifier: { x: 300, y: 460, size: 48, fill: "#155196" },
    },
    forest: {
      file: "forest.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 320, maxSize: 188, minSize: 64, fill: "#ffffff" },
      qualifier: { x: 300, y: 460, size: 48, fill: "#ffffff" },
    },
    bia: {
      file: "bia.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 320, maxSize: 188, minSize: 64, fill: "#ffffff" },
      qualifier: { x: 300, y: 460, size: 48, fill: "#ffffff" },
    },
    special: {
      file: "special.svg",
      viewBox: "0 0 600 600",
      number: { x: 300, y: 320, maxSize: 132, minSize: 42, fill: "#ffffff" },
      qualifier: { x: 300, y: 450, size: 44, fill: "#ffffff" },
    },
  };

  function cleanToken(value) {
    return String(value || "")
      .replace(/[\u200B-\u200D\uFEFF\u200E\u200F]/g, "")
      .replace(/[()]/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function splitRefs(rawRef) {
    const parts = [];
    for (const chunk of String(rawRef || "").split(/\s*[:;]\s*/)) {
      for (const part of chunk.split(ROUTE_SLASH_SPLIT)) {
        for (const sub of part.split(ROUTE_COMMA_SPLIT)) {
          for (const token of sub.split(NETWORK_SPLIT)) {
            const value = cleanToken(token);
            if (value) parts.push(value);
          }
        }
      }
    }
    return parts;
  }

  function parseNumberAndQualifier(rest) {
    const value = String(rest || "").trim();
    const letter = value.match(/^([A-Z])\s*[- ]\s*(\d[\dA-Z\/]*)(?:\s+(.+))?$/i);
    if (letter) {
      return {
        number: `${letter[1].toUpperCase()}-${letter[2].toUpperCase()}`,
        qualifier: cleanToken(letter[3] || ""),
      };
    }
    const match = value.match(/^([A-Z]?\d[\dA-Z]*(?:[\/-][0-9A-Z]+)?)(?:\s+(.+))?$/i);
    if (!match) return null;
    return {
      number: match[1].toUpperCase(),
      qualifier: cleanToken(match[2] || ""),
    };
  }

  function templateFor(network, state, prefix, number) {
    if (network !== "state") return network;
    const stateCode = normalizeState(state);
    const routeState = normalizeState(prefix);
    if (routeState === "SR") {
      const digits = Number(String(number || "").replace(/[^0-9]/g, ""));
      const lettered = /^[A-Z]-?/i.test(String(number || ""));
      if (stateCode === "VA") {
        return lettered || digits >= 600 ? "stateVASecondary" : "stateVA";
      }
      return STATE_TEMPLATES[stateCode] || "stateSecondary";
    }
    if (STATE_TEMPLATES[routeState]) return STATE_TEMPLATES[routeState];
    if (!routeState) return STATE_TEMPLATES[stateCode] || "state";
    return "state";
  }

  function parseToken(token, state, options) {
    const value = cleanToken(token);
    if (!value) return null;
    const normalized = value.toUpperCase();

    if (
      /^\d+(?:st|nd|rd|th)\b/i.test(value) ||
      (/^\d+\s+[A-Z]/i.test(value) &&
        !/^\d+\s+(?:Truck|Bus|Alt|Alternate|Bypass|Business|Spur|Express|Expressway)\b/i.test(value))
    ) {
      return null;
    }

    if (
      normalized === "STATE ROUTE" ||
      normalized.startsWith("STATE ROUTE ") ||
      normalized === "STATE ROAD" ||
      normalized.startsWith("STATE ROAD ")
    ) {
      const rest = value.replace(/^State\s+(?:Route|Road)\s*/i, "");
      return parseWithNetwork("state", rest, state, "SR");
    }
    if (normalized === "COUNTY ROAD" || normalized.startsWith("COUNTY ROAD ")) {
      const rest = value.replace(/^County\s+Road\s*/i, "");
      return parseWithNetwork("county", rest, state, "CR");
    }
    if (normalized === "TOWNSHIP ROAD" || normalized.startsWith("TOWNSHIP ROAD ")) {
      const rest = value.replace(/^Township\s+Road\s*/i, "");
      return parseWithNetwork("county", rest, state, "TR");
    }
    if (normalized === "FOREST ROUTE" || normalized.startsWith("FOREST ROUTE ")) {
      const rest = value.replace(/^Forest\s+Route\s*/i, "");
      return parseWithNetwork("forest", rest, state, "FR");
    }

    const prefixMatch = value.match(/^([A-Za-z]+)\s*[- ]?\s*(.*)$/);
    if (prefixMatch) {
      const prefix = prefixMatch[1].toUpperCase();
      const rest = prefixMatch[2].trim();
      if (NETWORK_ALIASES[prefix]) {
        return parseWithNetwork(NETWORK_ALIASES[prefix], rest, state, prefix);
      }
      if (SPECIAL_ALIASES.has(prefix)) {
        return {
          kind: "special",
          code: normalized,
          label: value,
          qualifier: "",
          template: "special",
          hasNumber: false,
        };
      }
    }

    if (/^[A-Z]?\d/.test(value)) {
      if (!options || !options.allowBare) return null;
      const parsed = parseNumberAndQualifier(value);
      if (!parsed) return null;
      return makeRoute(
        "state",
        parsed.number,
        parsed.qualifier,
        state,
        "SR",
        templateFor("state", state, "")
      );
    }

    if (SPECIAL_ALIASES.has(normalized) || /\d/.test(value)) {
      return {
        kind: "special",
        code: normalized,
        label: value,
        qualifier: "",
        template: "special",
        hasNumber: false,
      };
    }
    return null;
  }

  function parseWithNetwork(kind, rest, state, prefix) {
    const parsed = parseNumberAndQualifier(rest);
    if (!parsed) {
      if (!/\d/.test(rest)) return null;
      return {
        kind: "special",
        code: cleanToken(`${prefix} ${rest}`).toUpperCase(),
        label: cleanToken(`${prefix} ${rest}`),
        qualifier: "",
        template: "special",
        hasNumber: false,
      };
    }
    return makeRoute(kind, parsed.number, parsed.qualifier, state, prefix);
  }

  function makeRoute(kind, number, qualifier, state, prefix, templateOverride) {
    return {
      kind,
      code: `${prefix || "SR"}-${number}${qualifier ? ` ${qualifier}` : ""}`.trim(),
      label: number,
      qualifier: qualifier || "",
      template: templateOverride || templateFor(kind, state, prefix, number),
      hasNumber: true,
    };
  }

  function parseRouteRefs(rawRef, state, options) {
    const value = String(rawRef || "").trim();
    const routePart = value.includes(" · ") ? value.slice(0, value.indexOf(" · ")) : value;
    const routes = [];
    for (const token of splitRefs(routePart)) {
      const route = parseToken(token, state, options);
      if (route) routes.push(route);
    }
    return routes;
  }

  function streetName(rawRef, state, options) {
    const value = String(rawRef || "").trim();
    const separator = value.lastIndexOf(" · ");
    if (separator > 0) return value.slice(separator + 3).trim();
    const routes = parseRouteRefs(value, state, options);
    return routes.length && routes.every((route) => route.kind !== "special")
      ? ""
      : value;
  }

  function escapeXml(value) {
    return String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fontSizeFor(label, maxSize, minSize) {
    const length = String(label || "").length;
    const factor = length <= 2 ? 1 : length === 3 ? 0.8 : length === 4 ? 0.62 : 0.48;
    return Math.max(minSize, Math.round(maxSize * factor));
  }

  function prepareSvg(svg) {
    return String(svg || "")
      .replace(/<\?xml[\s\S]*?\?>/gi, "")
      .replace(/<!DOCTYPE[\s\S]*?>/gi, "")
      .replace(/<script\b[\s\S]*?<\/script>/gi, "")
      .replace(/\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, "")
      .trim()
      .replace(/<svg\b/i, '<svg class="route-marker-svg"');
  }

  function renderMarker(route, templateSvg) {
    const spec = TEMPLATE_SPECS[route.template] || TEMPLATE_SPECS.special;
    let svg = prepareSvg(templateSvg);
    if (!svg.includes("</svg>")) return "";
    const label = route.label;
    const numberSize = fontSizeFor(label, spec.number.maxSize, spec.number.minSize);
    const numberAttrs = [
      `x="${spec.number.x}"`,
      `y="${spec.number.y}"`,
      'text-anchor="middle"',
      'dominant-baseline="middle"',
      'font-family="Arial, Helvetica, sans-serif"',
      'font-weight="700"',
      `font-size="${numberSize}"`,
      `fill="${spec.number.fill}"`,
    ].join(" ");
    let overlay = `<text ${numberAttrs}>${escapeXml(label)}</text>`;
    if (route.qualifier) {
      overlay += `<text x="${spec.qualifier.x}" y="${spec.qualifier.y}" text-anchor="middle" dominant-baseline="middle" font-family="Arial, Helvetica, sans-serif" font-weight="700" font-size="${spec.qualifier.size}" fill="${spec.qualifier.fill}">${escapeXml(route.qualifier)}</text>`;
    }
    svg = svg.replace("</svg>", `${overlay}</svg>`);
    return svg;
  }

  function templateFiles() {
    return [...new Set(Object.values(TEMPLATE_SPECS).map((spec) => spec.file))];
  }

  return {
    TEMPLATE_SPECS,
    templateFiles,
    parseRouteRefs,
    streetName,
    renderMarker,
    prepareSvg,
  };
});
