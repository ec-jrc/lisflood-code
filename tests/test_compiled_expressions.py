"""
Unit tests of the compiled expressions of the hydrological modules (evapowater, groundwater, opensealed,
riceirrigation, soil, soilloop, surface_routing, waterstorage) against the plain numpy expressions.
With float64 operands the results must be identical, NaN included; float32 operands are evaluated by numpy.
"""
import numpy as np
import pytest
from lisflood.global_modules.add1 import NumpyModified
from lisflood.global_modules.settings import MaskInfo
from lisflood.hydrological_modules import (evapowater, groundwater, opensealed, riceirrigation, soil, soilloop,
                                           surface_routing, waterstorage)


N = 1000


def same(a, b):
    return a.dtype == b.dtype and np.array_equal(a, b, equal_nan=True)


def operands(rng, dtype):
    UpstreamEva, ChanM3 = rng.uniform(0, 5, N), rng.uniform(0, 50, N)
    UpstreamEva[:6] = [0.0, -1.0, np.nan, 50.0, 5.0, 5.0]
    ChanM3[:6] = [0.0, 10.0, 10.0, np.nan, 5.0, 4.0]
    return [x.astype(dtype) for x in (UpstreamEva, ChanM3, 0.1 * ChanM3, rng.uniform(0, 1, N))]


def storage(rng, dtype):
    x = rng.uniform(-5, 300, N)
    x[:3] = [0.0, np.nan, 10.0]
    return x.astype(dtype)


def wrap(day):
    return np.where(day < 0, 365 + day, day)


DIMS = ['vegetation', 'pixel']


def rain(rng, dtype, shape):
    x = (rng.exponential(5, shape) * (rng.random(shape) > 0.3)).astype(dtype)
    x.flat[:4] = [0.0, -0.0, np.nan, 100.0]
    return x


class TestEvapowater:
    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    def test_open_water_evaporation_iteration(self, dtype):
        UpstreamEva, ChanM3, ChanLeft, EvaAddM3 = operands(np.random.default_rng(3), dtype)
        ChanHelp = np.maximum(ChanM3 - UpstreamEva, ChanLeft)
        EvaIter = np.maximum(UpstreamEva - (ChanM3 - ChanHelp), 0)
        expected_add = EvaAddM3 + (UpstreamEva - EvaIter)
        new_chan, new_eva = evapowater.open_water_evaporation_iteration(UpstreamEva, ChanM3, ChanLeft, EvaAddM3)
        assert same(new_chan, ChanHelp) and same(new_eva, EvaIter)
        assert same(EvaAddM3, expected_add)
        assert new_chan.dtype == dtype


class TestGroundwater:
    @pytest.fixture
    def rng(self):
        return np.random.default_rng(13)

    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    @pytest.mark.parametrize('threshold_map', [True, False])
    def test_lower_zone_outflow(self, rng, dtype, threshold_map):
        K, LZ, Threshold = rng.uniform(0, 1, N).astype(dtype), storage(rng, dtype), rng.uniform(0, 50, N).astype(dtype)
        if not threshold_map:
            Threshold = 20.0
        expected_outflow = np.maximum(np.minimum(K * LZ, LZ - Threshold), 0)
        expected_LZ = LZ - expected_outflow
        assert same(groundwater.lower_zone_outflow(K, LZ, Threshold), expected_outflow)
        assert same(LZ, expected_LZ)

    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    def test_lower_zone_percolation_and_loss(self, rng, dtype):
        LZ, Perc, LossStep = storage(rng, dtype), rng.uniform(0, 5, N).astype(dtype), rng.uniform(0, 3, N).astype(dtype)
        Cum = rng.uniform(0, 10, N).astype(dtype)
        expected_LZ = LZ + Perc
        expected_loss = np.maximum(np.minimum(LossStep, expected_LZ), 0.0)
        expected_cum = Cum + expected_loss
        loss, new_LZ = groundwater.lower_zone_percolation_and_loss(LZ, Perc, LossStep, Cum)
        assert same(loss, expected_loss) and same(new_LZ, expected_LZ - expected_loss)
        assert same(LZ, expected_LZ) and same(Cum, expected_cum)


class TestOpensealed:
    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    @pytest.mark.parametrize('SMaxSealed', [0.5, 0.0])
    def test_open_water_and_sealed_soil(self, monkeypatch, dtype, SMaxSealed):
        zero = np.zeros(N, dtype)
        monkeypatch.setattr(MaskInfo, 'instance', staticmethod(lambda: type('M', (), {'in_zero': lambda self: zero.copy()})()))
        rng = np.random.default_rng(2)
        Rain, SnowMelt, EWRef = (rng.exponential(4, N) * (rng.random(N) > 0.4) for _ in range(3))
        Rain[:5], SnowMelt[:5], EWRef[:5] = [0, -3, np.nan, 50, 1], [0, 1, 1, np.nan, -5], [1, 1, 1, 1, np.nan]
        Cum, DRF, WF = rng.uniform(0, 0.6, N), rng.uniform(0, 0.4, N), rng.uniform(0, 0.4, N)
        Rain, SnowMelt, EWRef, Cum, DRF, WF = (x.astype(dtype) for x in (Rain, SnowMelt, EWRef, Cum, DRF, WF))
        Cum_numpy = Cum.copy()
        RainSnowmelt = np.maximum(Rain + SnowMelt, zero)
        EWaterAct = np.maximum(np.minimum(EWRef, RainSnowmelt) * 1.0, zero)
        InterSealed = np.minimum(np.maximum(SMaxSealed - Cum_numpy, zero), RainSnowmelt)
        Cum_numpy += InterSealed
        TASealed = np.maximum(np.minimum(Cum_numpy, EWRef), zero)
        expected = (RainSnowmelt, EWaterAct, InterSealed, TASealed, np.maximum(Cum_numpy - TASealed, zero),
                    DRF * (RainSnowmelt - InterSealed) + WF * (RainSnowmelt - EWaterAct))
        result = opensealed.open_water_and_sealed_soil(Rain, SnowMelt, EWRef, SMaxSealed, Cum, DRF, WF)
        assert all(same(r, e) for r, e in zip(result, expected))
        assert same(Cum, Cum_numpy)


    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    def test_open_water_and_sealed_soil_scalar_storage(self, monkeypatch, dtype):
        zero = np.zeros(N, dtype)
        monkeypatch.setattr(MaskInfo, 'instance', staticmethod(lambda: type('M', (), {'in_zero': lambda self: zero.copy()})()))
        rng = np.random.default_rng(3)
        Rain, SnowMelt, EWRef, DRF, WF = (rng.uniform(0, 5, N).astype(dtype) for _ in range(5))
        RainSnowmelt = np.maximum(Rain + SnowMelt, zero)
        EWaterAct = np.maximum(np.minimum(EWRef, RainSnowmelt) * 1.0, zero)
        InterSealed = np.minimum(np.maximum(0.5 - 0.0, zero), RainSnowmelt)
        Cum = 0.0 + InterSealed
        TASealed = np.maximum(np.minimum(Cum, EWRef), zero)
        expected = (RainSnowmelt, EWaterAct, InterSealed, TASealed, np.maximum(Cum - TASealed, zero),
                    DRF * (RainSnowmelt - InterSealed) + WF * (RainSnowmelt - EWaterAct))
        result = opensealed.open_water_and_sealed_soil(Rain, SnowMelt, EWRef, 0.5, 0.0, DRF, WF)
        assert all(same(r, e) for r, e in zip(result, expected))


class TestRiceirrigation:
    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    @pytest.mark.parametrize('CalendarDay', [5, 100, 140, 150, 200, 300, 364])
    def test_paddy_rice_water_use(self, monkeypatch, dtype, CalendarDay):
        zero = np.zeros(N, dtype)
        monkeypatch.setattr(MaskInfo, 'instance', staticmethod(lambda: type('M', (), {'in_zero': lambda self: zero.copy()})()))
        rng = np.random.default_rng(17)
        planting, harvest = rng.uniform(1, 365, N).round().astype(dtype), rng.uniform(1, 365, N).round().astype(dtype)
        fraction, WS1, W1, WFC1 = rng.uniform(0, 0.3, N), rng.uniform(50, 120, N), rng.uniform(0, 100, N), rng.uniform(30, 60, N)
        EWRef, ESAct, Ta = rng.uniform(0, 5, N), rng.uniform(0, 3, N), rng.uniform(0, 3, N)
        MMtoM3, M3toMM, SoilFraction, UZ = rng.uniform(1e3, 1e6, N), rng.uniform(1e-6, 1e-3, N), rng.uniform(-0.1, 1, N), rng.uniform(0, 50, N)
        fraction, WS1, W1, WFC1, EWRef, ESAct, Ta, MMtoM3, M3toMM, SoilFraction, UZ = (
            x.astype(dtype) for x in (fraction, WS1, W1, WFC1, EWRef, ESAct, Ta, MMtoM3, M3toMM, SoilFraction, UZ))
        pl_20, pl_10, ha_20, ha_10 = wrap(planting - 20), wrap(planting - 10), wrap(harvest - 20), wrap(harvest - 10)
        day = CalendarDay
        saturation = np.where((day >= pl_20) & (day < pl_10), 0.1 * ((WS1 - W1) * fraction * MMtoM3 * 1.0), zero)
        evaporation = np.maximum(EWRef - (ESAct + Ta), 0) * fraction * MMtoM3
        flooding = np.where((day >= pl_10) & (day < planting), 10.0 * fraction * MMtoM3 * 1.0 + evaporation, zero)
        growing = (day >= planting) & (day < ha_20)
        percolation = np.where(growing, 2.0 * fraction * MMtoM3 * 1.0, zero)
        expected = saturation + flooding + np.where(growing, evaporation, zero) + percolation
        drainage = np.where((day >= ha_10) & (day < harvest), 0.1 * ((WS1 - WFC1) * fraction * MMtoM3 * 1.0), zero)
        expected_UZ = UZ + np.where(SoilFraction > 0.0, (drainage + percolation) * M3toMM / SoilFraction, 0.0)
        result = riceirrigation.paddy_rice_water_use(day, planting, harvest, 10.0, 2.0, fraction, WS1, W1, WFC1, EWRef, ESAct, Ta,
                                             MMtoM3, M3toMM, 1.0, SoilFraction, UZ)
        assert same(result, expected) and same(UZ, expected_UZ)


class TestSoil:
    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    def test_soil_moisture_theta(self, dtype):
        rng = np.random.default_rng(19)
        SoilFraction = rng.uniform(0, 1, (3, N)) * (rng.random((3, N)) > 0.3)
        SoilFraction[:, :3] = 0.0
        W1a, W1b, W2 = (rng.uniform(0, 300, (3, N)) for _ in range(3))
        SoilDepthTotal = rng.uniform(300, 2000, (3, N))
        SoilDepthTotal[1, 5], W1a[0, 6] = 0.0, np.nan
        SoilFraction, W1a, W1b, W2, SoilDepthTotal = (x.astype(dtype) for x in (SoilFraction, W1a, W1b, W2, SoilDepthTotal))
        indexes = [([0], [0], 0), ([1], [1], 1), ([2], [2], 2)]
        Theta = NumpyModified(np.zeros((3, N), dtype), DIMS)
        Theta_numpy = Theta.copy()
        with np.errstate(all='ignore'):
            for i in range(3):
                Theta_numpy[i] = SoilFraction[i] * (W1a[i] + W1b[i] + W2[i]) / SoilDepthTotal[i]
            fraction_sum = np.sum(SoilFraction, 0)
            expected = np.where(fraction_sum > 0, np.sum(Theta_numpy, 0) / fraction_sum, 0)
            ThetaAll = soil.soil_moisture_theta(NumpyModified(SoilFraction, DIMS), W1a, W1b, W2, SoilDepthTotal, indexes, Theta)
        assert same(ThetaAll, expected) and same(np.asarray(Theta), np.asarray(Theta_numpy))


class TestSoilloop:
    @pytest.fixture
    def rng(self):
        return np.random.default_rng(5)

    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    def test_canopy_potential_rates(self, rng, dtype):
        LAITerm, CropCoef = rng.uniform(0, 1, (3, N)).astype(dtype), rng.uniform(0.5, 1.5, (3, N)).astype(dtype)
        EWRef, ETRef = rng.uniform(0, 8, N).astype(dtype), rng.uniform(0, 8, N).astype(dtype)
        LAITerm[0, :3], EWRef[:3], ETRef[:3] = [0.0, 1.0, np.nan], [0.0, -1.0, 2.0], [np.nan, 0.0, -2.0]
        index_landuse = np.array([2, 0, 1])
        TaInterceptionMax, TranspirMax = soilloop.canopy_potential_rates(LAITerm, EWRef, ETRef, CropCoef, index_landuse)
        assert same(TaInterceptionMax, EWRef[None] * (1. - LAITerm))
        assert same(TranspirMax, CropCoef[index_landuse] * ETRef[None] * (1. - LAITerm))

    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    def test_soil_water_depletion_fraction(self, rng, dtype):
        ETRef = rng.uniform(0, 12, N).astype(dtype)
        CropGroupNumber = rng.choice([1, 2, 2.5, 3, 4, 5], N).astype(dtype)
        ETRef[:3], CropGroupNumber[:3] = [0.0, 100.0, np.nan], [1, 2, 3]
        p = 1 / (0.76 + 1.5 * np.minimum(0.1 * ETRef * 1.0, 1.0)) - 0.10 * (5 - CropGroupNumber)
        p = np.where(CropGroupNumber <= 2.5, p + (np.minimum(0.1 * ETRef * 1.0, 1.0) - 0.6) / (
            CropGroupNumber * (CropGroupNumber + 3)), p)
        assert same(soilloop.soil_water_depletion_fraction(ETRef, 1.0, CropGroupNumber), np.maximum(np.minimum(p, 1.0), 0))


class TestSurfaceRouting:
    @pytest.fixture
    def rng(self):
        return np.random.default_rng(11)

    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    @pytest.mark.parametrize('vegetation', [([0], [0]), ([1, 2], [2, 0])])
    def test_surface_runoff_soil(self, rng, dtype, vegetation):
        iveg_list, iveg_list_pres = vegetation
        SoilFraction = rng.uniform(0, 1, (3, N)).astype(dtype)
        Available, Infiltration = rain(rng, dtype, (3, N)), rain(rng, dtype, (3, N))
        expected = np.sum(SoilFraction[iveg_list_pres] * np.maximum(Available[iveg_list] - Infiltration[iveg_list], 0), 0)
        assert same(surface_routing.surface_runoff_soil(SoilFraction, Available, Infiltration, iveg_list_pres, iveg_list), expected)

    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    @pytest.mark.parametrize('pixel_length_map', [False, True])
    def test_runoff_and_sideflow(self, rng, dtype, pixel_length_map):
        DirectRunoff, UZ, LZ = rain(rng, dtype, N), rain(rng, dtype, N), rain(rng, dtype, N)
        SurfaceRunSoil, MMtoM3 = rain(rng, dtype, (3, N)), rng.uniform(1e3, 1e6, N).astype(dtype)
        InvPixelLength, InvDtSec = 1 / 5000.0, 1 / 86400.0
        if pixel_length_map:
            InvPixelLength = rng.uniform(1 / 6000.0, 1 / 4000.0, N).astype(dtype)
        SurfaceRunoff = DirectRunoff + np.sum(SurfaceRunSoil, 0)
        result = surface_routing.runoff_and_sideflow(DirectRunoff, SurfaceRunSoil, UZ, LZ, MMtoM3, InvPixelLength, InvDtSec, [0, 2], 1)
        expected = (SurfaceRunoff, SurfaceRunoff + UZ + LZ, DirectRunoff * MMtoM3 * InvPixelLength * InvDtSec,
                    np.sum(SurfaceRunSoil[[0, 2]], 0) * MMtoM3 * InvPixelLength * InvDtSec,
                    SurfaceRunSoil[1] * MMtoM3 * InvPixelLength * InvDtSec)
        assert all(same(r, e) for r, e in zip(result, expected))

    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    @pytest.mark.parametrize('Beta', [0.6, 0.5, 1.0])
    def test_overland_flow_storage_and_runoff(self, rng, dtype, Beta):
        alpha = [rng.uniform(1, 5, N).astype(dtype) for _ in range(3)]
        Q = [rain(rng, dtype, N) for _ in range(3)]
        Qavg = [rain(rng, dtype, N) for _ in range(3)]
        IsChannel, M3toMM, MMtoM3 = rng.random(N) > 0.8, rng.uniform(1e-6, 1e-3, N).astype(dtype), rng.uniform(1e3, 1e6, N).astype(dtype)
        UZ, LZ = rain(rng, dtype, N), rain(rng, dtype, N)
        result = surface_routing.overland_flow_storage_and_runoff(5000.0, *alpha, *Q, Beta, *Qavg, IsChannel, 86400.0, M3toMM, UZ, LZ,
                                                         MMtoM3, 1 / 6.0)
        M3 = [5000.0 * alpha[i] * Q[i] ** Beta for i in range(3)]
        QallAvg, M3all = Qavg[0] + Qavg[1] + Qavg[2], M3[0] + M3[1] + M3[2]
        OFToChanM3 = np.where(IsChannel, QallAvg * 86400.0, 0)
        ToChanM3Runoff = (UZ + LZ) * MMtoM3 + OFToChanM3
        expected = (*M3, Q[0] + Q[1] + Q[2], QallAvg, M3all, OFToChanM3, M3all * M3toMM, ToChanM3Runoff, ToChanM3Runoff * (1 / 6.0))
        assert all(same(r, e) for r, e in zip(result, expected))


class TestWaterstorage:
    @pytest.mark.parametrize('dtype', [np.float64, np.float32])
    @pytest.mark.parametrize('lake_dtype', [np.float64, np.float32])
    def test_water_storage_maps(self, dtype, lake_dtype):
        rng = np.random.default_rng(29)
        Theta1a, Theta1b, Theta2 = (rng.uniform(0, 0.5, (3, N)).astype(dtype) for _ in range(3))
        Depth1a, Depth1b, Depth2 = (rng.uniform(100, 800, (3, N)).astype(dtype) for _ in range(3))
        UZ, CumInterception = rng.uniform(0, 100, (3, N)).astype(dtype), rng.uniform(0, 5, (3, N)).astype(dtype)
        LZ, CumInterSealed, SnowCover = (rng.uniform(0, 300, N).astype(dtype) for _ in range(3))
        Other, Forest, Irrigation, Direct, riverM, oflowM = (rng.uniform(0, 1, N).astype(dtype) for _ in range(6))
        lakeM, reservoirM = rng.uniform(0, 1, N).astype(lake_dtype), np.zeros(N, lake_dtype)
        Theta1a[0, :2], UZ[1, :2] = np.nan, [0.0, np.nan]
        result = waterstorage.water_storage_maps(Theta1a, Depth1a, Theta1b, Depth1b, Theta2, Depth2, UZ, LZ, CumInterception,
                                           CumInterSealed, SnowCover, Other, Forest, Irrigation, Direct, riverM, oflowM,
                                           lakeM, reservoirM)

        def layer(Theta, Depth):
            return ((Theta[0] * Depth[0]) * Other + (Theta[1] * Depth[1]) * Forest + (Theta[2] * Depth[2]) * Irrigation) / 1000
        soil = layer(Theta1a, Depth1a) + layer(Theta1b, Depth1b) + layer(Theta2, Depth2)
        groundwater = (UZ[0] * Other + UZ[1] * Forest + UZ[2] * Irrigation + LZ) / 1000
        snow = SnowCover / 1000
        cum = (CumInterception[0] * Other + CumInterception[1] * Forest + CumInterception[2] * Irrigation + CumInterSealed * Direct) / 1000
        expected = (riverM + oflowM, lakeM + reservoirM, soil, groundwater, snow, cum,
                    riverM + oflowM + lakeM + reservoirM + soil + groundwater + snow + cum)
        assert all(same(r, e) for r, e in zip(result, expected))
