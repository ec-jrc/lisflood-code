"""
Unit tests for the earthkit-hydro bridge (lisflood.global_modules.
earthkit_network) behind the useEarthkitHydro reporting path (default True).

The end-to-end suite cannot reliably catch a regression here: if the bridge
breaks or earthkit-hydro is missing, the PCRaster fallback silently takes
over. These tests pin the two
contracts the bridge must uphold:

  1. Accumulation - a RiverNetwork built by the bridge from a numpy Ldd must
     reproduce PCRaster accuflux on the in-domain (compressed) cells.
  2. Zone means - ek_sample_zone_means must reproduce the inherited
     TimeoutputTimeseries.sample() tss values for multi-cell gauge zones
     (the pcraster.areaaverage(expr, spatialId) path), including
     Decimal('NaN') handling and the final-step file write.

Characterization tests: they pin current behaviour so an earthkit-hydro
upgrade that breaks the bridge is caught by the suite, not by a silently
different run. No settings files or test datasets are required.
"""

import types
from decimal import Decimal

import numpy as np
import pcraster
import pytest

from lisflood.global_modules.earthkit_network import (
    compute_gauge_zone_codes,
    earthkit_available,
    ek_sample_zone_means,
    ek_upstream_sum,
    ek_upstream_sum_batch,
    ek_weighted_fill,
    ek_zone_mean_from_zone_cells,
    ek_zone_mean_at_gauges,
    ek_zone_cell_index,
    get_earthkit_network,
)

requires_earthkit = pytest.mark.skipif(
    not earthkit_available(), reason='earthkit-hydro not installed')


def east_flow_ldd(nrows=10, ncols=10):
    """Sound Ldd: every cell flows east (pcr keypad code 6), last column pits (5)."""
    ldd = np.zeros((nrows, ncols), dtype=np.int32)
    for r in range(nrows):
        for c in range(ncols):
            ldd[r, c] = 6 if c < ncols - 1 else 5
    return ldd


def compress_like_lisflood(array_2d, ldd_2d):
    """Flatten to LISFLOOD's compressed order (row-major valid d8 cells)."""
    valid = (ldd_2d > 0) & (ldd_2d <= 9)
    return np.asarray(array_2d, dtype=np.float64).ravel(order='C')[valid.ravel()]


class TestRiverNetworkAccumulation:

    @requires_earthkit
    def test_upstream_sum_matches_pcraster_accuflux(self):
        pcraster.setclone(10, 10, 1.0, 0.0, 0.0)
        ldd = east_flow_ldd()
        field = np.random.default_rng(42).random((10, 10))
        ldd_pcr = pcraster.ldd(pcraster.numpy2pcr(pcraster.Nominal, ldd, 0))
        acc_pcr = pcraster.pcr2numpy(
            pcraster.accuflux(ldd_pcr,
                              pcraster.numpy2pcr(pcraster.Scalar, field, np.nan)),
            np.nan)
        net = get_earthkit_network(ldd)
        acc_ek = ek_upstream_sum(net, compress_like_lisflood(field, ldd))
        # PCRaster Scalar accumulates in float32, earthkit in float64: allow
        # float32-level rounding differences.
        np.testing.assert_allclose(
            acc_ek, compress_like_lisflood(acc_pcr, ldd), rtol=1e-6, atol=1e-9)

    @requires_earthkit
    def test_network_is_cached_per_ldd(self):
        pcraster.setclone(8, 8, 1.0, 0.0, 0.0)
        ldd = east_flow_ldd(8, 8)
        assert get_earthkit_network(ldd) is get_earthkit_network(ldd.copy())


class TestUpstreamSumBatch:
    """The batched helper must match stacked per-row scalar calls bit-for-bit
    and reject a mis-shaped (non-2D / wrong-axis) input."""

    @requires_earthkit
    def test_batch_matches_per_row_bit_identical(self):
        pcraster.setclone(10, 10, 1.0, 0.0, 0.0)
        ldd = east_flow_ldd()
        net = get_earthkit_network(ldd)
        rng = np.random.default_rng(7)
        n_nodes = ek_upstream_sum(net, compress_like_lisflood(
            np.ones((10, 10)), ldd)).shape[0]
        weights = rng.random(n_nodes)
        fields = [rng.random(n_nodes) for _ in range(5)]
        per_row = np.stack(
            [ek_upstream_sum(net, f, node_weights=weights) for f in fields])
        batched = ek_upstream_sum_batch(net, np.stack(fields),
                                        node_weights=weights)
        assert np.array_equal(batched, per_row)

    @requires_earthkit
    def test_batch_matches_per_row_unweighted(self):
        pcraster.setclone(10, 10, 1.0, 0.0, 0.0)
        ldd = east_flow_ldd()
        net = get_earthkit_network(ldd)
        rng = np.random.default_rng(11)
        n_nodes = ek_upstream_sum(net, compress_like_lisflood(
            np.ones((10, 10)), ldd)).shape[0]
        fields = [rng.random(n_nodes) for _ in range(3)]
        per_row = np.stack([ek_upstream_sum(net, f) for f in fields])
        batched = ek_upstream_sum_batch(net, np.stack(fields))
        assert np.array_equal(batched, per_row)

    @requires_earthkit
    def test_non_2d_input_raises(self):
        pcraster.setclone(10, 10, 1.0, 0.0, 0.0)
        ldd = east_flow_ldd()
        net = get_earthkit_network(ldd)
        n_nodes = ek_upstream_sum(net, compress_like_lisflood(
            np.ones((10, 10)), ldd)).shape[0]
        with pytest.raises(ValueError):
            ek_upstream_sum_batch(net, np.ones(n_nodes))

    @requires_earthkit
    def test_wrong_axis_layout_raises(self):
        # node axis must be last; a (n_nodes, n_series) array is rejected by
        # the node_weights broadcast (trailing-axis mismatch).
        pcraster.setclone(10, 10, 1.0, 0.0, 0.0)
        ldd = east_flow_ldd()
        net = get_earthkit_network(ldd)
        n_nodes = ek_upstream_sum(net, compress_like_lisflood(
            np.ones((10, 10)), ldd)).shape[0]
        weights = np.ones(n_nodes)
        transposed = np.ones((n_nodes, 3))
        with pytest.raises(ValueError):
            ek_upstream_sum_batch(net, transposed, node_weights=weights)


def confluent_ldd(nrows, ncols, seed):
    """Random acyclic Ldd with many confluences: every cell flows S, SE or E
    (pcr codes 2, 3, 6); last row flows E, last column flows S, corner pit."""
    rng = np.random.default_rng(seed)
    ldd = rng.choice([2, 3, 6], size=(nrows, ncols)).astype(np.int32)
    ldd[-1, :] = 6
    ldd[:, -1] = 2
    ldd[-1, -1] = 5
    return ldd


class TestUpstreamSumBatchKernel:
    """The numba batch kernel must be bit-identical (np.array_equal) to the
    scalar earthkit-hydro oracle, never touch its input and never dispatch to
    earthkit-hydro's own traversal."""

    @staticmethod
    def _setup(nrows, ncols, seed):
        pcraster.setclone(nrows, ncols, 1.0, 0.0, 0.0)
        ldd = confluent_ldd(nrows, ncols, seed)
        net = get_earthkit_network(ldd)
        return net, int(((ldd > 0) & (ldd <= 9)).sum())

    @requires_earthkit
    @pytest.mark.parametrize('seed', [1, 2, 3])
    @pytest.mark.parametrize('weighted', [False, True])
    def test_confluent_network_bit_identical(self, seed, weighted):
        net, n_nodes = self._setup(23, 31, seed)
        rng = np.random.default_rng(100 + seed)
        weights = rng.random(n_nodes) * 1e3 if weighted else None
        fields = rng.random((7, n_nodes)) * rng.choice([1e-9, 1.0, 1e9], size=(7, 1))
        per_row = np.stack(
            [ek_upstream_sum(net, f, node_weights=weights) for f in fields])
        batched = ek_upstream_sum_batch(net, fields, node_weights=weights)
        assert batched.dtype == np.float64
        assert np.array_equal(batched, per_row)

    @requires_earthkit
    @pytest.mark.parametrize('weighted', [False, True])
    def test_input_not_mutated(self, weighted):
        net, n_nodes = self._setup(15, 17, 5)
        rng = np.random.default_rng(5)
        fields = rng.random((4, n_nodes))
        weights = rng.random(n_nodes) if weighted else None
        fields_before, weights_before = fields.copy(), None if weights is None else weights.copy()
        out = ek_upstream_sum_batch(net, fields, node_weights=weights)
        assert np.array_equal(fields, fields_before)
        if weights is not None:
            assert np.array_equal(weights, weights_before)
        assert not np.shares_memory(out, fields)

    @requires_earthkit
    def test_single_row(self):
        net, n_nodes = self._setup(12, 9, 9)
        f = np.random.default_rng(9).random((1, n_nodes))
        assert np.array_equal(ek_upstream_sum_batch(net, f),
                              ek_upstream_sum(net, f[0])[None, :])

    @requires_earthkit
    def test_non_contiguous_input(self):
        net, n_nodes = self._setup(12, 9, 4)
        f = np.random.default_rng(4).random((n_nodes, 3)).T   # F-ordered view
        per_row = np.stack([ek_upstream_sum(net, r) for r in f])
        assert np.array_equal(ek_upstream_sum_batch(net, f), per_row)

    @requires_earthkit
    def test_node_axis_length_mismatch_raises(self):
        net, n_nodes = self._setup(12, 9, 4)
        with pytest.raises(ValueError):
            ek_upstream_sum_batch(net, np.ones((2, n_nodes - 5)))

    @requires_earthkit
    def test_batch_does_not_dispatch_to_earthkit(self, monkeypatch):
        import lisflood.global_modules.earthkit_network as m
        net, n_nodes = self._setup(10, 10, 6)
        f = np.random.default_rng(6).random((3, n_nodes))
        expected = np.stack([ek_upstream_sum(net, r) for r in f])

        def boom(*a, **k):
            raise AssertionError('batch path must not call earthkit upstream.sum')
        monkeypatch.setattr(m._ekh.upstream, 'sum', boom)
        assert np.array_equal(ek_upstream_sum_batch(net, f), expected)


class TestPreweightedBuffer:
    """The pre-weighted buffer path must equal the stack + weight-multiply path
    exactly."""

    @staticmethod
    def _setup(nrows, ncols, seed):
        return TestUpstreamSumBatchKernel._setup(nrows, ncols, seed)

    @requires_earthkit
    @pytest.mark.parametrize('seed', [1, 2])
    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    def test_buffered_equals_stack_path(self, seed, dtype):
        net, n_nodes = self._setup(23, 31, seed)
        rng = np.random.default_rng(200 + seed)
        weights = rng.random(n_nodes) * 1e3
        fields = [(rng.random(n_nodes) * 1e3).astype(dtype) for _ in range(5)]
        old = ek_upstream_sum_batch(
            net, np.stack([np.asarray(f, dtype=np.float64) for f in fields]),
            node_weights=weights)
        buf = np.empty((len(fields), n_nodes), dtype=np.float64)
        ek_weighted_fill(buf, fields, weights)
        new = ek_upstream_sum_batch(net, buf, preweighted=True)
        assert new is buf
        assert np.array_equal(new, old)
        # the persistent buffer can be refilled and reused
        ek_weighted_fill(buf, fields, weights)
        assert np.array_equal(ek_upstream_sum_batch(net, buf, preweighted=True), old)

    @requires_earthkit
    def test_preweighted_validation(self):
        net, n_nodes = self._setup(12, 9, 4)
        buf = np.ones((2, n_nodes))
        with pytest.raises(ValueError):
            ek_upstream_sum_batch(net, buf, node_weights=np.ones(n_nodes), preweighted=True)
        with pytest.raises(ValueError):
            ek_upstream_sum_batch(net, buf.astype(np.float32), preweighted=True)
        with pytest.raises(ValueError):
            ek_upstream_sum_batch(net, np.ones((2, n_nodes - 5)), preweighted=True)

class TestZoneMeans:

    def test_zone_mean_matches_numpy_oracle(self):
        field = np.array([1.0, 2.0, 3.0, 4.0, 10.0, 20.0, 5.0])
        # non-contiguous codes on purpose (5 and 17)
        codes = np.array([5, 5, 0, 17, 17, 0, 5], dtype=np.int64)
        means = ek_zone_mean_at_gauges(None, field, codes, 2)
        assert means[5] == pytest.approx(8.0 / 3.0)
        assert means[17] == pytest.approx(7.0)

    def test_zone_mean_nan_cells_are_propagated(self):
        means = ek_zone_mean_at_gauges(None, np.array([1.0, np.nan]),
                                       np.array([1, 1], dtype=np.int64), 1)
        assert np.isnan(means[1])

    def test_compute_gauge_zone_codes_maps_nan_to_zero(self):
        gauge_map = np.array([[1.0, np.nan], [3.0, 3.0]])
        maskflat = np.array([False, False, True, False])
        zone_codes, n_codes = compute_gauge_zone_codes(gauge_map, maskflat, 3)
        np.testing.assert_array_equal(zone_codes, [1, 0, 3])
        assert n_codes == 3



class TestEkSampleZoneMeans:
    """tss-row equivalence with the PCRaster .sample() path."""

    @staticmethod
    def _fake_tss(zone_codes, n_codes, codes_id, n_rows=3, final_step=3):
        """Minimal TimeoutputTimeseries stand-in with the zone attributes
        prepared in __init__ (compute_gauge_zone_codes) and a write recorder."""
        tss = types.SimpleNamespace(
            _userModel=types.SimpleNamespace(
                currentTimeStep=lambda: tss.current_step[0],
                firstTimeStep=lambda: 1,
                nrTimeSteps=lambda: final_step),
            _spatialDatatype=None,
            _sampleValues=[[None] * len(codes_id) for _ in range(n_rows)],
            _codesId=codes_id,
            _ncodesId=len(codes_id),
            _ek_zone_codes=zone_codes,
            _ek_n_codes=n_codes,
            current_step=[1],
            written=[],
        )
        tss._writeTssFile = lambda: tss.written.append(tss.current_step[0])
        return tss

    @requires_earthkit
    def test_row_matches_pcraster_areaaverage(self):
        # zone 5 at flat cells 0,1; zone 17 at flat cell 5 of a 2x3 domain
        # (all in-mask, so the compressed field covers all 6 cells);
        # exactly representable values so the float32 casts agree bit-for-bit.
        gauge_map = np.array([[5.0, 5.0, np.nan], [np.nan, np.nan, 17.0]])
        zone_codes, n_codes = compute_gauge_zone_codes(
            gauge_map, np.zeros(6, dtype=bool), 2)
        tss = self._fake_tss(zone_codes, n_codes, [5, 17])
        ek_sample_zone_means(tss, np.array([2.0, 6.0, 0.0, 0.0, 0.0, 10.0]))
        np.testing.assert_array_equal(tss._sampleValues[0], [4.0, 10.0])
        assert tss._spatialDatatype == 'VALUESCALE.Scalar'

    @requires_earthkit
    def test_nan_values_become_decimal_nan(self):
        gauge_map = np.array([[5.0, np.nan], [np.nan, 17.0]])
        zone_codes, n_codes = compute_gauge_zone_codes(
            gauge_map, np.zeros(4, dtype=bool), 2)
        tss = self._fake_tss(zone_codes, n_codes, [5, 17])
        ek_sample_zone_means(tss, np.array([np.nan, 0.0, 0.0, 8.0]))
        # Decimal('NaN') compares unequal to itself (IEEE rules), which is why
        # _writeTssFile treats it as a sentinel: test via is_nan(), not ==.
        assert isinstance(tss._sampleValues[0][0], Decimal)
        assert tss._sampleValues[0][0].is_nan()
        assert tss._sampleValues[0][1] == 8.0

    @requires_earthkit
    def test_tss_written_only_on_final_step(self):
        gauge_map = np.array([[5.0, np.nan], [np.nan, 17.0]])
        zone_codes, n_codes = compute_gauge_zone_codes(
            gauge_map, np.zeros(4, dtype=bool), 2)
        tss = self._fake_tss(zone_codes, n_codes, [5, 17])
        for step, vals in [(1, [2.0, 0.0, 0.0, 8.0]),
                           (2, [4.0, 0.0, 0.0, 8.0]),
                           (3, [6.0, 0.0, 0.0, 8.0])]:
            tss.current_step[0] = step
            ek_sample_zone_means(tss, np.array(vals, dtype=np.float64))
        assert tss.written == [3]



class TestZoneMeanFromZoneCells:
    """Zone means computed from the values at the zone cells only must equal the
    full-grid zone means exactly."""

    @pytest.mark.parametrize('dtype', [np.float32, np.float64])
    @pytest.mark.parametrize('n_codes', [3, 60])
    def test_matches_zone_mean_at_gauges_on_full_grid(self, dtype, n_codes):
        rng = np.random.default_rng(7)
        n = 5000
        codes = np.zeros(n, dtype=np.int64)
        cells = rng.choice(n, 300, replace=False)
        # non-contiguous codes; 99 is never used, 3 may be absent
        codes[cells] = rng.choice([5, 17, 42], cells.size)
        field = (rng.standard_normal(n) * 1e3).astype(dtype)
        field[cells[:5]] = np.nan
        field[cells[5:8]] = np.inf
        field[cells[8:10]] = -np.inf
        field[cells[10:30]] *= -1
        full = ek_zone_mean_at_gauges(None, field, codes, n_codes)
        zi = ek_zone_cell_index(codes, n_codes)
        new = ek_zone_mean_from_zone_cells(field[zi[0]], zi)
        assert full.shape == new.shape
        assert np.array_equal(full, new, equal_nan=True)

    def test_no_zone_cells_matches_zone_mean_at_gauges(self):
        codes = np.zeros(10, dtype=np.int64)
        field = np.arange(10.0)
        zi = ek_zone_cell_index(codes, 2)
        assert np.array_equal(
            ek_zone_mean_at_gauges(None, field, codes, 2),
            ek_zone_mean_from_zone_cells(field[zi[0]], zi), equal_nan=True)


    def test_sample_zone_means_cells_only_equals_full(self):
        gauge_map = np.array([[5.0, 5.0], [np.nan, 17.0]])
        zone_codes, n_codes = compute_gauge_zone_codes(
            gauge_map, np.zeros(4, dtype=bool), 2)
        vals = np.array([1.5, 2.5, 9.0, 8.0])
        out = []
        for pre in (False, True):
            tss = TestEkSampleZoneMeans._fake_tss(
                zone_codes, n_codes, [5, 17], n_rows=1, final_step=99)
            if pre:
                zi = ek_zone_cell_index(zone_codes, n_codes)
                ek_sample_zone_means(tss, vals[zi[0]], cells_only=True)
            else:
                ek_sample_zone_means(tss, vals)
            out.append(list(tss._sampleValues[0]))
        assert out[0] == out[1] == [2.0, 8.0]
