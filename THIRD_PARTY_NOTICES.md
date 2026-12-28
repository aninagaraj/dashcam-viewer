# Third-party notices

This project includes or links to the following third-party work.

## MapLibre GL JS 4.7.1

- Project: https://github.com/maplibre/maplibre-gl-js
- License: BSD-3-Clause
- Use: browser map renderer, loaded from `unpkg.com` at runtime with SRI.
- The MapLibre stylesheet and script remain subject to the MapLibre license.

## OpenStreetMap raster tiles

- Data: © OpenStreetMap contributors
- License: Open Database License (ODbL), https://www.openstreetmap.org/copyright
- Use: raster map tiles loaded from `tile.openstreetmap.org` at runtime.
- Tile use is subject to the OpenStreetMap tile usage policy.

## Navigation marker

- File: `viewer/navigation-arrow.svg`
- Source: original vector artwork created for this project.
- License: MIT, the same license as this repository.

## Flip-clock styling

The Pure Dark flip-clock visual style in the viewer is modeled after the
flip-clock page at <https://digitalclock.live/flip-clock/>. No code, fonts,
images, or other assets from that site are bundled; the HUD flip clock is
implemented locally.

## Route-marker templates

The SVG templates under `viewer/route-markers/templates/` are either original
shapes created for this project or blanked copies/derivations of public U.S.
route-marker artwork. The templates contain no route numbers; the renderer adds
them at runtime.

Original/local templates:

- `state-dc.svg`, `state-de.svg`, `state-primary.svg`, `state-secondary.svg`,
  `county.svg`, `forest.svg`, `bia.svg`, and `special.svg`

Derived from public-domain or public-domain-equivalent sources (accessed
2026-12-28):

- `I-blank.svg`: derived from the Wikimedia Commons Interstate route shield
  blank, <https://commons.wikimedia.org/wiki/File:I-blank.svg> (public
  domain / MUTCD; see also
  <https://commons.wikimedia.org/wiki/Commons:Licensing/U.S._road_shields>).
  The Interstate shield design is a trademark of the Federal Highway
  Administration; this project is not affiliated with or endorsed by FHWA,
  and the shield is used only to depict an Interstate route.
- `US_blank.svg`: derived from
  <https://commons.wikimedia.org/wiki/File:US_000_template.svg> (public
  domain, based on the Federal Highway Administration's *Standard Highway
  Signs* / MUTCD).
- `Virginia_blank.svg`: derived from
  <https://commons.wikimedia.org/wiki/File:Virginia_blank.svg> and
  `Circle_sign_0000_(Virginia)_template.svg` from
  <https://commons.wikimedia.org/wiki/Circle_signs>; Virginia Supplement to
  the MUTCD, public domain (`PD-MUTCD-VA`,
  <https://commons.wikimedia.org/wiki/Template:PD-MUTCD-VA>).
- `state-wv.svg`: based on West Virginia route-marker blanks in
  <https://commons.wikimedia.org/wiki/Category:West_Virginia_road_signs>;
  simple geometry, PD-simple / public-domain-equivalent.
- `state-pa.svg`: derived from the Pennsylvania route-marker blank; public
  domain under the Pennsylvania Supplement to the MUTCD (`PD-MUTCD-PA`,
  <https://commons.wikimedia.org/wiki/Template:PD-MUTCD-PA>).
- `state-md.svg`: derived from `MD blank.svg` in
  <https://commons.wikimedia.org/wiki/Category:PD_MUTCD_MD>; Maryland MUTCD,
  public domain (`PD-MUTCD-MD`,
  <https://commons.wikimedia.org/wiki/Template:PD-MUTCD-MD>).
- `state-ny.svg`: derived from the New York State route-marker blank; New
  York State Supplement to the MUTCD, public domain (`PD-MUTCD-NY`,
  <https://commons.wikimedia.org/wiki/Template:PD-MUTCD-NY>).

License terms can vary by source file and jurisdiction. Retain this notice and
verify the current license and attribution requirements on the linked source
pages before redistributing. The project does not claim exclusive rights in
public-domain road-sign designs.

## Dashcam data and geocoding

The viewer does not bundle Census, OSM road, or dashcam GPS data. Census
geocoder results are subject to the U.S. Census Bureau terms of use. OSM road
data is subject to the Open Database License.

## SimpleMaps US Cities

- Data: `data/simplemaps_uscities_basicv1/uscities.csv` (user-supplied; not
  bundled in this repository)
- Source: SimpleMaps US Cities Basic, https://simplemaps.com/data/us-cities
- License: governed by the SimpleMaps license accepted when obtaining the data;
  it restricts public redistribution of the database.
- Use: optional nearest-city lookup for dashcam GPS comments.
- The viewer displays a linked SimpleMaps attribution in the map attribution
  control when city lookup is used.

## Optional OSM road data

`contrib/osm-roads/` consumes OpenStreetMap extracts from Geofabrik. The
database built from those extracts is subject to the Open Database License
(ODbL), https://www.openstreetmap.org/copyright.

## Python dependencies

- `tqdm`: MPL-2.0 AND MIT; project <https://github.com/tqdm/tqdm>.
- `psycopg` / `psycopg-binary` (optional `roads` extra): LGPL-3.0-only;
  project <https://github.com/psycopg/psycopg>, documentation
  <https://www.psycopg.org/psycopg3/docs/>.
