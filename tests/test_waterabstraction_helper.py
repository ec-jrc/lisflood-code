"""
Unit test of the compiled element-wise steps of the water abstraction module (waterabstraction_helper) against the plain
numpy expressions. With float64 operands the results must be identical, NaN included; float32 operands are evaluated
by numpy.
"""
import numpy as np
import pytest
from lisflood.global_modules.settings import MaskInfo
from lisflood.hydrological_modules import waterabstraction_helper as helper

N = 1000


def same(a, b):
    return a.dtype == b.dtype and np.array_equal(a, b, equal_nan=True)


def volumes(rng, dtype, n=1, scale=1e4):
    """ Volume-like maps: zeros, negatives and NaN included. """
    out = []
    for _ in range(n):
        x = rng.exponential(scale, N) * (rng.random(N) > 0.3)
        x[:4] = [0.0, -5.0, np.nan, scale]
        out.append(x.astype(dtype))
    return out


class TestWaterAbstractionHelper:
    @pytest.fixture(params=[np.float64, np.float32])
    def dtype(self, request, monkeypatch):
        zero = np.zeros(N, request.param)
        monkeypatch.setattr(MaskInfo, 'instance', staticmethod(lambda: type('M', (), {'in_zero': lambda self: zero.copy()})()))
        return request.param

    @pytest.fixture
    def rng(self):
        return np.random.default_rng(31)

    def test_required_water_use_totals(self, rng, dtype):
        a = volumes(rng, dtype, 23)
        (dom, liv, ind, ene, paddy, irr, gw_dom, gw_liv, gw_ind, sw_dom, sw_liv, sw_ind, sw_irr, gw_irr,
         c_gw_dom, c_gw_liv, c_gw_ind, c_sw_dom, c_sw_liv, c_sw_ind, c_ene, c_gw_irr, c_sw_irr) = a
        MMtoM3 = rng.uniform(1e3, 1e6, N).astype(dtype)
        gw_no_return = gw_dom + gw_liv + gw_ind
        sw = sw_dom + sw_liv + sw_ind + ene + sw_irr + paddy
        c_gw = (c_gw_dom + c_gw_liv + c_gw_ind) * MMtoM3
        c_sw = (c_sw_dom + c_sw_liv + c_sw_ind + c_ene) * MMtoM3
        expected = (dom + liv + ind + ene + paddy + irr, sw, sw + gw_irr + gw_no_return, c_gw, c_sw,
                    (c_gw_irr + c_sw_irr) * MMtoM3 + paddy + c_gw + c_sw, c_sw + sw_irr + paddy)
        result = helper.required_water_use_totals(dom, liv, ind, ene, paddy, irr, gw_dom, gw_liv, gw_ind, sw_dom, sw_liv,
                                                  sw_ind, sw_irr, gw_irr, c_gw_dom, c_gw_liv, c_gw_ind, c_sw_dom, c_sw_liv,
                                                  c_sw_ind, c_ene, c_gw_irr, c_sw_irr, MMtoM3)
        assert all(same(r, e) for r, e in zip(result, expected))

    def test_lakes_reservoirs_abstraction(self, rng, dtype):
        used = rng.uniform(0, 1, N).astype(dtype)
        required, potential, lakes, reservoirs = volumes(rng, dtype, 4)
        with np.errstate(all='ignore'):
            actual = np.minimum(used * required, potential)
            fraction = np.where(required > 0, actual / required, np.zeros(N, dtype))
            emptying = np.where(potential > 0, actual / potential, np.zeros(N, dtype))
            expected = (actual, fraction, lakes * emptying, reservoirs * emptying, np.maximum(required - actual, 0.))
            result = helper.lakes_reservoirs_abstraction(used, required, potential, lakes, reservoirs)
        assert all(same(r, e) for r, e in zip(result, expected))

    def test_pixel_available_water_from_channels(self, rng, dtype):
        ChanM3, EFlow = volumes(rng, dtype)[0], rng.uniform(0, 1, N).astype(dtype)
        expected = np.maximum(ChanM3 - EFlow * 86400.0, np.zeros(N, dtype))
        assert same(helper.pixel_available_water_from_channels(ChanM3, EFlow, 86400.0), expected)

    def test_surface_water_shortage_and_withdrawal(self, rng, dtype):
        required, actual, channel, lakes, reservoirs = volumes(rng, dtype, 5)
        expected = (np.maximum(required - actual, 0.), channel + lakes + reservoirs)
        result = helper.surface_water_shortage_and_withdrawal(required, actual, channel, lakes, reservoirs)
        assert all(same(r, e) for r, e in zip(result, expected))

    def test_channel_allocation(self, rng, dtype):
        required_irr, = volumes(rng, dtype)
        area_irr, shortage, area_no_return = volumes(rng, dtype, 3)
        with np.errstate(all='ignore'):
            balance = area_irr - shortage
            actual_irr = np.maximum(balance, 0.)
            met_irr = np.minimum(np.where(area_irr > 0, actual_irr / area_irr, 0.), 1.)
            actual_no_return = np.maximum(area_no_return - np.maximum(-balance, 0.), 0.)
            met_no_return = np.minimum(np.where(area_no_return > 0, actual_no_return / area_no_return, 0.), 1.)
            result = helper.channel_allocation_actual(area_irr, shortage, required_irr, area_no_return)
        assert all(same(r, e) for r, e in zip(result, (met_irr, required_irr * met_irr, met_no_return)))

    def test_surface_water_actual_irrigation_and_fractions(self, rng, dtype):
        required, channel = volumes(rng, dtype, 2)
        lakes, met_irr, met_no_return = (rng.uniform(0, 1, N).astype(dtype) for _ in range(3))
        expected = (required * lakes + channel, np.minimum(lakes + met_irr * (1 - lakes), 1.),
                    np.minimum(lakes + met_no_return * (1 - lakes), 1.))
        result = helper.surface_water_actual_irrigation_and_fractions(required, lakes, channel, met_irr, met_no_return)
        assert all(same(r, e) for r, e in zip(result, expected))

    def test_actual_consumption_and_irrigation_abstraction(self, rng, dtype):
        c_gw_irr, c_sw_irr, c_ene, c_dom, c_liv, c_ind = volumes(rng, dtype, 6)
        met, MMtoM3 = rng.uniform(0, 1, N).astype(dtype), rng.uniform(1e3, 1e6, N).astype(dtype)
        paddy, sw_irr, gw_irr = volumes(rng, dtype, 3)
        irrigation = c_gw_irr + c_sw_irr * met
        expected = (irrigation, (irrigation + c_ene + c_dom + c_liv + c_ind) * MMtoM3 + paddy, sw_irr + gw_irr)
        result = helper.actual_consumption_and_irrigation_abstraction(c_gw_irr, c_sw_irr, met, c_ene, c_dom, c_liv, c_ind,
                                                                      MMtoM3, paddy, sw_irr, gw_irr)
        assert all(same(r, e) for r, e in zip(result, expected))

    @pytest.mark.parametrize('EPIC', [0, 'map'])
    def test_irrigation_application(self, rng, dtype, EPIC):
        abstraction, = volumes(rng, dtype)
        EPIC = 0 if EPIC == 0 else volumes(rng, dtype)[0] * 0.5
        M3toMM, MMtoM3 = rng.uniform(1e-6, 1e-3, N).astype(dtype), rng.uniform(1e3, 1e6, N).astype(dtype)
        SoilFraction = rng.uniform(-0.1, 1, N).astype(dtype)
        WFilla, WFillb = rng.uniform(30, 50, N).astype(dtype), rng.uniform(30, 50, N).astype(dtype)
        W1a, W1b = rng.uniform(20, 50, N).astype(dtype), rng.uniform(20, 50, N).astype(dtype)
        W1, Ta, IrriLossCUM = W1a + W1b, rng.uniform(0, 3, N).astype(dtype), rng.uniform(0, 10, N).astype(dtype)
        args = [x.copy() for x in (W1a, W1b, W1, Ta, IrriLossCUM)]
        with np.errstate(all='ignore'):
            irrigation = np.maximum(abstraction - EPIC, 0)
            demand = np.where(SoilFraction > 0, irrigation * M3toMM / SoilFraction, 0)
            demand_b = np.maximum(demand - (WFilla - W1a), 0)
            new_a = np.where(W1a >= WFilla, W1a, np.minimum(WFilla, W1a + demand))
            new_b = np.where(W1b >= WFillb, W1b, np.minimum(WFillb, W1b + demand_b))
            diff = new_a + new_b - W1
            expected = (new_a, new_b, new_a + new_b, Ta + demand - diff, IrriLossCUM + (irrigation * 0.7 - diff * MMtoM3 * SoilFraction))
            helper.irrigation_application(abstraction, EPIC, M3toMM, SoilFraction, WFilla, WFillb, MMtoM3, 0.7, *args)
        assert all(same(r, e) for r, e in zip(args, expected))

    def test_eflow_indicator(self, rng, dtype):
        ChanQ, EFlow = volumes(rng, dtype)[0], rng.uniform(0, 1e4, N).astype(dtype)
        expected = np.where(ChanQ < EFlow, np.zeros(N, dtype) + 1.0, np.zeros(N, dtype))
        assert same(helper.eflow_indicator(ChanQ, EFlow), expected)
