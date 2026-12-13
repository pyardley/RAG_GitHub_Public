# Feature switching

At the same commit, the staff screens change their fields from the database feature switch, the application's calculation scheme, and environment settings. The branch name does not do that by itself.

`origin/rst-8885-letter-template-fix` is a letter-template branch. Letter copy lives in the locale files, so that branch would change letters, not the input fields, unless its tip is a different commit from `40708d41`. Confirm the commit on the test system, not only on the Mac clone.

## What is switched on

Run this on each database. It lists every feature switch and whether the application currently treats it as on.

```sql
SELECT feature_key,
       enabled,
       activation_time,
       office_id,
       enabled
         AND (activation_time IS NULL OR activation_time <= NOW()) AS switched_on
FROM feature_switchings
ORDER BY feature_key;
```

A row is on when `enabled` is true and `activation_time` is null or already in the past. `office_id` is stored, but the screens do not filter on it: `FeatureSwitching.active?` is called without an office. The only key this code reads is `band_calculation`. That is the row that changes the paper-application fields.

On the test system, run this in a Rails console. It lists the features the application currently treats as on, using the same rule as `FeatureSwitching.active?`.

```ruby
FeatureSwitching.where(enabled: true)
  .where("activation_time IS NULL OR activation_time <= ?", Time.zone.now)
  .order(:feature_key)
  .pluck(:feature_key, :activation_time, :office_id)
```

This prints every stored feature and whether that rule says it is active:

```ruby
FeatureSwitching.order(:feature_key).each do |feature|
  puts [
    feature.feature_key,
    "active=#{FeatureSwitching.active?(feature.feature_key)}",
    "enabled=#{feature.enabled}",
    "activation_time=#{feature.activation_time.inspect}",
    "office_id=#{feature.office_id.inspect}"
  ].join("  ")
end
```

## Switch on every feature

The application defines one feature, `band_calculation`. The README tells you to create that row from a Rails console. Seeds do not insert it, so a fresh local database has an empty `feature_switchings` table. An `UPDATE` then changes nothing, because there is no row to update.

This insert is the whole population. `activation_time` stays null so the row is on immediately. The next request reads the table. A restart is not required.

```sql
INSERT INTO feature_switchings
  (feature_key, enabled, activation_time, office_id, created_at, updated_at)
VALUES ('band_calculation', true, NULL, NULL, NOW(), NOW())
ON CONFLICT (feature_key) DO UPDATE
SET enabled = true,
    activation_time = NULL,
    updated_at = NOW();
```

If the table already has other rows, this turns those on as well. This checkout does not read any key except `band_calculation`.

```sql
UPDATE feature_switchings
SET enabled = true,
    activation_time = NULL,
    updated_at = NOW();
```

From a Rails console, `band_calculation` is the only known feature. The loop creates that row when the table is empty, and turns on every row already stored. `activation_time` is cleared so a future date cannot leave a switch enabled but still off.

```ruby
%w[band_calculation].each do |feature_key|
  FeatureSwitching.find_or_initialize_by(feature_key: feature_key)
    .update!(enabled: true, activation_time: nil)
end

FeatureSwitching.find_each do |feature|
  feature.update!(enabled: true, activation_time: nil)
end

FeatureSwitching.order(:feature_key).pluck(:feature_key, :enabled, :activation_time)
FeatureSwitching.active?(:band_calculation)
```

`FeatureSwitching.active?(:band_calculation)` returns `true` when the paper-application screens will use the UCD fields.

## Line a local database up with the test system

`feature_key` is unique, there is no foreign key, and the table is only a handful of rows. On the test system:

```sql
COPY (
  SELECT feature_key, enabled, activation_time, office_id
  FROM feature_switchings
  ORDER BY feature_key
) TO STDOUT WITH CSV HEADER;
```

Load that file into the local database:

```sql
CREATE TEMP TABLE feature_switch_import (
  feature_key text,
  enabled boolean,
  activation_time timestamp,
  office_id integer
);

\copy feature_switch_import FROM 'feature_switchings.csv' WITH CSV HEADER

INSERT INTO feature_switchings
  (feature_key, enabled, activation_time, office_id, created_at, updated_at)
SELECT feature_key, enabled, activation_time, office_id, NOW(), NOW()
FROM feature_switch_import
ON CONFLICT (feature_key) DO UPDATE
SET enabled = EXCLUDED.enabled,
    activation_time = EXCLUDED.activation_time,
    office_id = EXCLUDED.office_id,
    updated_at = NOW();
```

If the test export only contains `band_calculation`, this is enough on the Mac:

```sql
INSERT INTO feature_switchings
  (feature_key, enabled, activation_time, office_id, created_at, updated_at)
VALUES ('band_calculation', true, NULL, NULL, NOW(), NOW())
ON CONFLICT (feature_key) DO UPDATE
SET enabled = true,
    activation_time = NULL,
    updated_at = NOW();
```

Restart is not required. The next request reads the table.

`DWP_API_ENABLED`, `FREG_ENABLED`, and `NEW_LEGISLATION_ACTIVE_DATE` are environment variables, not rows in this table, so copy those separately if the postcode, fee lookup, or scheme cutoff still differ.
