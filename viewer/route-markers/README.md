# Route markers

Blank SVG templates and a small renderer for route markers in the road-sign
overlay.

The viewer parses route refs from the street annotation and renders the route
number into the matching blank template. `I-blank.svg` and `US_blank.svg` are
derived from public-domain U.S. interstate and U.S. highway shield blanks.
Virginia primary/secondary, West Virginia, Pennsylvania, New York, and
Maryland runtime templates are derived from public-domain route-marker
templates. Delaware, DC, county, forest, BIA, and special shapes are original
local templates. `state-dc.svg` intentionally retains its `DC` header; other
templates are blank and receive the route number from the renderer.

All US state abbreviations are recognized as state routes. A state-specific
template is used where one exists; otherwise the generic state shield is used.
Multi-route refs may be separated by `;`, `:`, `/`, a comma before a network
token, or whitespace before a network token.

See `THIRD_PARTY_NOTICES.md` in the repository root for template sources,
licensing notes, and the Interstate shield trademark notice. Verify the current
license and attribution requirements on the relevant Wikimedia Commons source
page before redistributing outside this project.
