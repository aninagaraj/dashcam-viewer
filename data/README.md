# Local city data

This repository does not bundle the SimpleMaps US Cities CSV. The SimpleMaps
license restricts public redistribution of the database.

To enable city lookup, obtain a licensed copy of the SimpleMaps US Cities
Basic dataset from <https://simplemaps.com/data/us-cities> and place
`uscities.csv` at:

```text
data/simplemaps_uscities_basicv1/uscities.csv
```

The `data/simplemaps_uscities_basicv1/` directory is ignored by Git. You can
also pass a different path with `--cities` or set `DASHCAM_CITIES`.

The annotator expects the standard SimpleMaps columns including `city`,
`state_id`, `state_name`, `county_name`, `lat`, `lng`, `population`, and
`incorporated`. The viewer displays the required linked SimpleMaps attribution
in its map attribution control.

City lookup is optional. Run with `--no-city` to skip it; county and state
lookups use the U.S. Census geocoder instead.
