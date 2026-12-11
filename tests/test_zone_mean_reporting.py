"""
Regression test for the zone-mean reporting path of time series.

A reported series is read straight from the 1D compressed array (single-cell
fast path) only when every code of its map occupies exactly one cell of the
domain. Otherwise (a code with several cells, or a code absent from the domain)
the series is reported as the mean over the cells of each zone:

  * useEarthkitHydro = 1: numpy zone means (earthkit_network.ek_sample_zone_means)
  * useEarthkitHydro = 0: PCRaster areaaverage via the inherited .sample()

This is the normal path for lake, reservoir, polder and catchment series, and
for any map with a code that is not inside the domain. Gauge maps are used here
only because they are a convenient way to build multi-cell zones in a small
case: the gauge map of the shipped test case has single-cell zones only, so this
test builds a modified map at run time (nothing is committed) and checks that
both reporting engines write the same .tss files. It also checks the zone path
was really used, so the test cannot pass silently through the single-cell path.

Upstream-area ("Ups") series are not covered: they need extra tss bindings.
"""
import glob
import os

import numpy as np
import xarray as xr
from osgeo import gdal

from lisflood.global_modules import earthkit_network
from lisflood.global_modules.zusatz import TimeoutputTimeseries
from lisflood.main import lisfloodexe
from .test_utils import setoptions

CASE_DIR = os.path.join(os.path.dirname(__file__), 'data', 'LF_ETRS89_UseCase')
SETTINGS = os.path.join(CASE_DIR, 'settings', 'base.xml')

# A code that exists only outside the model domain.
OUTSIDE_CODE = 99999.0
# Codes of the shipped map that are grown into multi-cell zones.
GROWN_CODES = (2787.0, 2821.0, 410.0)

# Series to compare: discharge plus the point (site) state/rate series.
OPTS_ON = ('repDischargeTs', 'repStateSites', 'repRateSites')
# Three daily steps are enough to exercise the reporting at every step.
STEP_START, STEP_END = '02/01/2016 06:00', '05/01/2016 06:00'


def build_multicell_map(dest):
    """Copy the ETRS89 outlets map; grow some of its codes into multi-cell zones and add
    one code outside the domain mask. Returns the list of grown codes."""
    src = os.path.join(CASE_DIR, 'maps', 'ec_outlets.nc')
    ds = xr.open_dataset(src).load()
    var = ds['outlets']
    arr = var.values.copy()
    mask = gdal.Open(os.path.join(CASE_DIR, 'maps', 'mask.map')).ReadAsArray() == 1
    # free cells: inside the domain and not already part of a zone
    free = mask & ~(arr > 0)

    grown = []
    for code in GROWN_CODES:
        rows, cols = np.nonzero(arr == code)
        if not len(rows):
            continue
        r, c = rows[0], cols[0]
        added = 0
        # take up to two free in-domain 4-neighbours, giving a zone of 2-3 cells
        for dr, dc in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            rr, cc = r + dr, c + dc
            if 0 <= rr < arr.shape[0] and 0 <= cc < arr.shape[1] and free[rr, cc]:
                arr[rr, cc] = code
                free[rr, cc] = False
                added += 1
                if added == 2:
                    break
        if added:
            grown.append(code)
    assert len(grown) >= 2, 'could not build two multi-cell zones'

    # one extra code on a cell outside the mask
    outside = np.argwhere(~mask & ~(arr > 0))
    arr[tuple(outside[0])] = OUTSIDE_CODE

    var.values[:] = arr
    ds.to_netcdf(dest)
    return grown


def run_case(tmp_path, name, gauges_file, earthkit, monkeypatch):
    """Run the short ETRS89 case; returns ({tss name: array}, call counters)."""
    out = tmp_path / name
    out.mkdir()
    counts = {'zone_means': 0, 'sample': 0, 'sample_compressed': 0}

    def counted(fn, key):
        def wrapper(*args, **kwargs):
            counts[key] += 1
            return fn(*args, **kwargs)
        return wrapper

    # Count calls without touching src/. ek_sample_zone_means is imported lazily
    # by the caller, so patching the module attribute is enough (if the function
    # does not exist, only the PCRaster .sample() counter is relevant).
    if hasattr(earthkit_network, 'ek_sample_zone_means'):
        monkeypatch.setattr(earthkit_network, 'ek_sample_zone_means',
                            counted(earthkit_network.ek_sample_zone_means, 'zone_means'))
    monkeypatch.setattr(TimeoutputTimeseries, 'sample',
                        counted(TimeoutputTimeseries.sample, 'sample'))
    monkeypatch.setattr(TimeoutputTimeseries, 'sample_compressed',
                        counted(TimeoutputTimeseries.sample_compressed, 'sample_compressed'),
                        raising=False)

    opts_off = [] if earthkit else ['useEarthkitHydro']
    opts_on = list(OPTS_ON) + (['useEarthkitHydro'] if earthkit else [])
    settings = setoptions(
        SETTINGS, opts_to_set=opts_on, opts_to_unset=opts_off,
        vars_to_set={'StepStart': STEP_START, 'StepEnd': STEP_END,
                     'DtSec': '86400', 'PathOut': str(out),
                     # the Gauges and Sites series both use the modified map
                     'Gauges': str(gauges_file), 'Sites': str(gauges_file)})
    lisfloodexe(settings)

    series = {}
    for f in sorted(glob.glob(str(out / '*.tss'))):
        series[os.path.basename(f)] = read_tss(f)
    return series, counts


def read_tss(path):
    """Read a PCRaster .tss file into a float array (rows = time steps)."""
    with open(path) as fh:
        lines = fh.read().splitlines()
    n_cols = int(lines[1])
    rows = [[float(v) for v in ln.split()] for ln in lines[2 + n_cols:] if ln.strip()]
    return np.array(rows, dtype=np.float64)


class TestZoneMeanReporting:
    def test_numpy_and_pcraster_zone_means_write_same_tss(self, tmp_path, monkeypatch):
        gauges = tmp_path / 'outlets_multicell.nc'
        grown = build_multicell_map(gauges)

        ek, ek_counts = run_case(tmp_path, 'ek', gauges, True, monkeypatch)
        monkeypatch.undo()
        pcr, pcr_counts = run_case(tmp_path, 'pcr', gauges, False, monkeypatch)

        # The multi-cell path must really have been used, not the single-cell one.
        assert ek_counts['sample_compressed'] == 0
        assert pcr_counts['sample_compressed'] == 0
        assert ek_counts['zone_means'] + ek_counts['sample'] > 0
        assert pcr_counts['sample'] > 0
        assert grown, 'no multi-cell zone was built'

        # Same set of files, same shape, same values. The tss files print values
        # with 6 significant digits (%14g) from float32 data: a last-bit
        # difference in the float32 mean (numpy vs PCRaster summation order) can
        # flip the 6th printed digit, i.e. up to 1e-5 relative. The tolerance is
        # therefore 2e-5 (the engine comparison in test_earthkit_network.py uses
        # 1e-6 on unrounded float64 values).
        assert 'dis.tss' in ek
        assert set(ek) == set(pcr)
        for name in ek:
            assert ek[name].shape == pcr[name].shape, name
            np.testing.assert_allclose(ek[name], pcr[name], rtol=2e-5, atol=1e-9,
                                       equal_nan=True, err_msg=name)
        # discharge must be real numbers, not all NaN
        assert np.isfinite(ek['dis.tss'][:, 1:]).any()
