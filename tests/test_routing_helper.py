"""
Unit tests of the element-wise routing helpers (routing_helper) against the literal numpy expressions.
With float64 operands the results must be identical, NaN included.
"""
import numpy as np
import pytest
from lisflood.hydrological_modules import routing_helper as helper

N = 1000


def same(a, b):
    return a.dtype == b.dtype and np.array_equal(a, b, equal_nan=True)


def flow(rng, scale=300.0):
    """ Discharge-like values: zeros, negatives, NaN and values at the 0.1 and 100 thresholds. """
    x = rng.exponential(scale, N) * (rng.random(N) > 0.2)
    x[:20] = np.tile([0.1, 100.0, -1.0, np.nan, 0.0], 4)
    return x


class TestRoutingHelper:
    @pytest.fixture
    def rng(self):
        return np.random.default_rng(7)

    def test_sideflow_kinematic(self, rng):
        S, InvL = flow(rng), 1.0 / rng.uniform(1000, 5000, N)
        is_kin = rng.random(N) > 0.3
        assert same(helper.sideflow_kinematic(S, is_kin, InvL, 1 / 3600.0), np.where(is_kin, S * InvL * (1 / 3600.0), 0))


    def test_sideflow_mct(self, rng):
        S = flow(rng)
        is_mct = rng.random(N) > 0.3
        assert same(helper.sideflow_mct(S, is_mct, 1 / 3600.0), np.where(is_mct, S * (1 / 3600.0), 0))


    def test_mct_clamp_avg(self, rng):
        Q, Avg = flow(rng), flow(rng)
        Avg[20:200] = Q[20:200] * rng.choice([0.01, 0.09, 0.1, 0.5, 11.0, 100.0], 180)
        is_mct = rng.random(N) > 0.3
        expected = np.where(is_mct & (Q > 0.1) & (Avg < 0.1 * Q), Q, Avg)
        expected = np.where(is_mct & (expected > 0.1) & (Q < 0.1 * expected), Q, expected)
        assert same(helper.mct_clamp_avg(Q, Avg, is_mct), expected)


    @pytest.mark.parametrize('case', ['too_large', 'too_small', 'only_q_above_100', 'only_avg_above_100', 'none', 'nan'])
    def test_dismask_warning_flag(self, case):
        Q, Avg = np.full(N, 50.0), np.full(N, 50.0)
        if case == 'too_large':
            Q[5], Avg[5] = 1500.0, 100.0
        elif case == 'too_small':
            Q[5], Avg[5] = 50.0, 1500.0
        elif case == 'only_q_above_100':
            Q[5], Avg[5] = 150.0, 30.0
        elif case == 'only_avg_above_100':
            Q[5], Avg[5] = 30.0, 150.0
        elif case == 'nan':
            Q[5], Avg[5] = np.nan, 500.0
        dismask = (Q > 100.) | (Avg > 100.)
        expected = np.any((Q[dismask] > 10 * Avg[dismask]) | (Q[dismask] < 0.1 * Avg[dismask]))
        assert helper.dismask_warning_flag(Q, Avg) == expected
        assert helper.dismask_warning_flag(Q, Avg) == (case in ('too_large', 'too_small'))


    def test_split_sideflow(self, rng):
        M3, M32 = flow(rng, 1e4), flow(rng, 1e4)
        M3Start, M3Limit = rng.uniform(0, 1e4, N), rng.uniform(0, 1e4, N)
        S1, QStart, InvL = flow(rng, 1e-3), rng.uniform(0, 5, N), 1.0 / rng.uniform(1000, 5000, N)
        S1[20:60] = rng.uniform(-1e-7, 1e-7, 40)
        M3[60:80] = M32[60:80] = 0.0
        ratio = np.where((M3 + M32) > 0, M3 / (M3 + M32), 0.0)
        main = np.where((M3 + M32 - M3Start) > M3Limit, ratio * S1, S1)
        main = np.where(np.abs(S1) < 1e-7, S1, main)
        assert same(helper.split_sideflow_main_channel(M3, M32, M3Start, M3Limit, S1), main)
        assert same(helper.split_sideflow_second_line(S1, main, QStart, InvL), (S1 - main) + QStart * InvL)


    def test_split_total_outflow_and_storage(self, rng):
        Q1, Q2, QLimit = flow(rng), flow(rng), rng.uniform(0, 200, N)
        assert same(helper.split_total_outflow(Q1, Q2, QLimit), np.maximum(Q1 + Q2 - QLimit, 0))
        assert same(helper.split_total_storage(Q1, Q2, QLimit), Q1 + Q2 - QLimit)


    def test_split_second_line_storage_and_area(self, rng):
        M32, M3Start, InvL = flow(rng, 1e4), flow(rng, 1e4), 1.0 / rng.uniform(1000, 5000, N)
        M32[20:40] = M3Start[20:40]
        expected = np.where((M32 - M3Start) < 0.0, M3Start, M32)
        assert same(helper.split_second_line_storage(M32, M3Start), expected)
        assert same(helper.split_cross_section_area_above_bankfull(expected, M3Start, InvL), (expected - M3Start) * InvL)


    def test_transmission_loss(self, rng):
        Q, TransOut = flow(rng), flow(rng)
        TransSub = rng.choice([0.0, 1e-6, 1e-3, 0.5], N)
        Dt = 300.0
        TransOutSub = np.where(TransSub > 1e-6, TransOut, Q)
        loss = np.where((Q - TransOutSub) > 0.0, (Q - TransOutSub) * Dt, 0.0)
        assert same(helper.transmission_loss_volume(Q, TransOut, TransSub, Dt), loss)
        wb, cum, lossq = rng.random(N), rng.random(N), rng.random(N)
        wb_ref, cum_ref, lossq_ref = wb + loss, cum + loss, lossq + loss / Dt
        helper.transmission_loss_accumulate(loss, Dt, wb, cum, lossq)
        assert same(wb, wb_ref) and same(cum, cum_ref) and same(lossq, lossq_ref)


    def test_float32_operands_keep_numpy_promotion(self, rng):
        S, InvL = flow(rng).astype(np.float32), 1.0 / rng.uniform(1000, 5000, N)
        is_kin = rng.random(N) > 0.3
        assert same(helper.sideflow_kinematic(S, is_kin, InvL, 1 / 3600.0), np.where(is_kin, S * InvL * (1 / 3600.0), 0))
        Q1, Q2, QLimit = (flow(rng).astype(np.float32) for _ in range(3))
        assert same(helper.split_total_outflow(Q1, Q2, QLimit), np.maximum(Q1 + Q2 - QLimit, 0))


# ---- Expressions with powers ----
def discharge(rng):
    """ Discharge-like values including zeros, denormals, exact powers of two and NaN. """
    Q = rng.exponential(300.0, N) * (rng.random(N) > 0.1)
    Q[:8] = [0.0, 5e-324, 1e-310, 1.0, 2.0, 1024.0, 0.5, np.nan]
    return Q


@pytest.fixture(params=[True, False], ids=['compiled', 'numpy'])
def pow_switch(request, monkeypatch):
    monkeypatch.setattr(helper, 'USE_COMPILED_POWERS', request.param)


@pytest.mark.usefixtures('pow_switch')
class TestRoutingPow:
    @pytest.fixture
    def rng(self):
        return np.random.default_rng(11)

    @pytest.mark.parametrize('array_exponent', [True, False])
    def test_channel_storage_and_back(self, rng, array_exponent):
        Q, L, Alpha = discharge(rng), rng.uniform(1000, 5000, N), rng.uniform(0.5, 5, N)
        Beta = rng.uniform(0.4, 0.8, N) if array_exponent else 0.6
        M3 = helper.channel_m3_from_q(L, Alpha, Q, Beta)
        assert same(M3, L * Alpha * Q ** Beta)
        InvL, InvAlpha, InvBeta = 1 / L, 1 / Alpha, 1 / Beta
        assert same(helper.q_from_channel_m3(M3, InvL, InvAlpha, InvBeta), (M3 * InvL * InvAlpha) ** InvBeta)

    @pytest.mark.parametrize('array_exponent', [True, False])
    def test_trans_out(self, rng, array_exponent):
        Q, up = discharge(rng), rng.random(N) > 0.3
        Sub, P = (rng.uniform(0, 1, N), rng.uniform(0.5, 3, N)) if array_exponent else (0.2, 1.5)
        assert same(helper.trans_out(Q, up, Sub, P), np.where(up, (Q ** (1.0 / P) - Sub) ** P, Q))

    @pytest.mark.parametrize('exponent', [-1.0, 0.5, 2.0])
    def test_scalar_exponents_numpy_evaluates_without_pow(self, rng, exponent):
        Q, L, Alpha = rng.exponential(300.0, 100 * N), rng.uniform(1000, 5000, 100 * N), np.ones(100 * N)
        assert same(helper.channel_m3_from_q(L, Alpha, Q, exponent), L * Alpha * Q ** exponent)
        up = rng.random(Q.size) > 0.3
        assert same(helper.trans_out(Q, up, 0.3, exponent), np.where(up, (Q ** (1.0 / exponent) - 0.3) ** exponent, Q))

    def test_flow_velocity(self, rng):
        Q, Area = discharge(rng), np.maximum(rng.uniform(0, 500, N), 0.01)
        assert same(helper.flow_velocity(Q, Area), np.minimum(Q / Area, 0.36 * Q ** 0.24))

    def test_float32_operands(self, rng):
        Q, Area = discharge(rng).astype(np.float32), np.full(N, 3.0, dtype=np.float32)
        assert same(helper.flow_velocity(Q, Area), np.minimum(Q / Area, 0.36 * Q ** 0.24))
