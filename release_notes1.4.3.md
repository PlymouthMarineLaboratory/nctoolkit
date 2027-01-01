# nctoolkit v1.4.3

This release adds eight new methods, makes regridding, merging and saving files faster, and improves the maps made by `pub_plot`. It also fixes some bugs that could affect results, and renames the `meridonial_*` methods.

## Changes that may affect your code

- **The `meridonial_*` methods have been renamed**, to correct the spelling. Use `meridional_mean`, `meridional_min`, `meridional_max` and `meridional_range`. The old names have been removed.
- **`ensemble_median` can give different results.** With an even number of values, it now gives the mean of the middle two. Previously it gave the lower one.
- **`vertical_mean` can give different results when thicknesses are supplied.** Cells that were exactly zero at the first time step were wrongly left out of the mean. They are now included.
- **`to_nc` now compresses files at zip level 1 by default**, instead of 9. This is much faster, and files are only a little bigger. Use `zip=9` for the previous behaviour.
- **`pub_plot` and `panel_plot` now smooth coarse grids by default.** Use `smooth=False` to draw each cell in a single colour.

## New methods

- `where`: keep the values that meet a condition, or that are within a mask. Other values become missing, or a value you choose.
- `clip`: limit values to a range.
- `fill_time`: fill gaps using other time steps, with linear, nearest, forward or backward filling. Requires CDO 2.3.0 or above.
- `tdiff`: calculate the difference between each time step and the one before it.
- `set_time_axis`: replace wrong or missing times with evenly spaced ones.
- `wrap_lon`: switch longitudes between 0 to 360 and -180 to 180.
- `set_attributes` and `delete_attributes`: change or remove global and variable attributes.

`fill_time`, `tdiff` and `set_time_axis` only work on single file datasets, and `wrap_lon` only works with regular lon/lat grids.

```python
ds.where(lambda x: x.sst > 10)
ds.clip(min=0, max=30)
ds.fill_time(method="forward", limit=3)
ds.tdiff()
ds.set_time_axis(start="2000-01-01", step="1 month")
ds.wrap_lon("-180-180")
ds.set_attributes({"title": "North Sea SST"})
ds.delete_attributes(["valid_min", "valid_max"], variable="sst")
```

## Improvements to existing methods

- `subset` can select by position in the grid, using `x` and `y`. This is useful for curvilinear grids. For example, `ds.subset(x=[0, 10], y=[0, 5])`. Positions count from 0, and both ends are included.
- `to_nc` has a new `chunks` argument, which sets the chunk sizes of the saved file. For example, `ds.to_nc("out.nc", chunks={"time": -1, "lat": 20, "lon": 20})`.
- The `zip` argument of `to_nc` also accepts a level from 1 to 9, or `"zstd"`. Files saved with zstd can only be read where the zstd HDF5 filter is installed.
- `is_corrupt` is faster, no longer writes a copy of each file, and detects truncated files that it previously missed. It names every corrupt file and gives the reason.

## Faster processing

- Grids are compared without running CDO on every file where possible, which speeds up regridding and merging.
- File metadata is remembered while a file is unchanged, so CDO is run less often.
- With a single file, the `cores` option now gives CDO more threads for the operations that benefit from them.
- When regridding several files conservatively, weights are reused even if the land mask changes with depth (CDO 2.4.0 and above).
- Merging files over time takes one step when the files have different variables (CDO 2.4.1 and above).

## Plotting

Improvements to `pub_plot`:

- Coarse grids are drawn smoothly, rather than as blocks of colour. Values at cell centres and the colour scale do not change.
- `extent` can cross the antimeridian, e.g. `extent=[170, -170, -45, -30]`.

Fixes to `pub_plot`:

- Regional maps of the southern hemisphere are no longer blank or cut off at 30°S.
- Global maps on curvilinear and unstructured grids no longer have a white strip at the edge, and cells touching a pole are drawn.
- Some NEMO files were drawn nearly blank, or with a blank stripe at the equator, because valid coordinates were treated as missing.
- Cells next to points without coordinates are no longer squashed.
- `extent` no longer reaches too far towards the poles for wide areas, and works for areas around the whole globe.
- Near-global maps in projections such as Mollweide are no longer too narrow.
- `grid=False` now works.

## Other bug fixes

- `to_dataframe` could crash Python when one file in a multi-file dataset was corrupt.
- nctoolkit now switches to `/var/tmp` when `/tmp` is nearly full, as intended. A temporary directory you have set is never replaced.
- `reset` now clears the zip and format settings, and releases temporary files that are no longer needed.

## Upgrading

```bash
pip install --upgrade nctoolkit
```

**Full changelog**: https://github.com/PlymouthMarineLaboratory/nctoolkit/compare/v1.4.2...v1.4.3
