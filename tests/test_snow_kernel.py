"""
Unit test of the compiled 3-zone snow update (snow_three_zone_update) against a plain numpy reference.

The reference is a plain loop over the 3 elevation zones.
With float64 inputs the kernel must reproduce it exactly.
"""
import numpy as np
import pytest

from lisflood.hydrological_modules.snow import snow_three_zone_update


def snow_three_zone_update_reference(Tavg, Precipitation, DeltaTSnow, TempSnow, SnowFactor, TempMelt, SeasSnowMeltCoef,
                         SummerSeason, DtDay, SnowCoverA, SnowCoverB, SnowCoverC):
    """ Reference equations: loop over the zones A (i=0), B (i=1), C (i=2). """
    SnowCoverS = [SnowCoverA, SnowCoverB, SnowCoverC]
    zero = lambda: np.zeros(Tavg.shape)
    Snow, Rain, SnowMelt, SnowCover = zero(), zero(), zero(), zero()
    for i in range(3):
        TavgS = Tavg + DeltaTSnow * (i - 1)
        SnowS = np.where(TavgS < TempSnow, SnowFactor * Precipitation, zero())
        RainS = np.where(TavgS >= TempSnow, Precipitation, zero())
        SnowMeltS = (TavgS - TempMelt) * SeasSnowMeltCoef * (1 + 0.01 * RainS) * DtDay
        if i < 2:
            IceMeltS = Tavg * 7.0 * DtDay * SummerSeason
        else:
            IceMeltS = TavgS * 7.0 * DtDay * SummerSeason
        SnowMax = 2000
        GlacierMeltCoef = 1 / 100
        GlacierMeltS = np.maximum(SnowCoverS[i] - SnowMax, zero()) * GlacierMeltCoef
        SnowCoverS[i] = SnowCoverS[i] - GlacierMeltS
        if i < 2:
            SnowCoverS[i + 1] = SnowCoverS[i + 1] + GlacierMeltS
            GlacierMeltS = zero()
        SnowMeltS = np.maximum(np.minimum(SnowMeltS + IceMeltS + GlacierMeltS, SnowCoverS[i]), zero())
        SnowCoverS[i] = SnowCoverS[i] + SnowS - SnowMeltS
        Snow += SnowS
        Rain += RainS
        SnowMelt += SnowMeltS
        SnowCover += SnowCoverS[i]
    return (*SnowCoverS, Snow / 3, Rain / 3, SnowMelt / 3, SnowCover / 3)


class TestSnowThreeZoneUpdate:
    @pytest.mark.parametrize('SnowFactor', [1.0, 1.13, 'array'])
    @pytest.mark.parametrize('icemelt_season', [False, True])
    @pytest.mark.parametrize('array_parameters', [False, True])
    def test_float64_results_identical_to_numpy_loop_reference(self, SnowFactor, icemelt_season, array_parameters):
        rng = np.random.default_rng(42)
        n = 5000
        Tavg = rng.uniform(-15, 25, n)
        Tavg[:n // 4] = rng.choice([-1.0, -0.5, 0.0, 1.0, 1.5], n // 4)  # on the snow / melt thresholds
        Precipitation = rng.exponential(5, n) * (rng.random(n) > 0.5)
        DeltaTSnow = rng.uniform(0, 4, n)
        SeasSnowMeltCoef = rng.uniform(0.5, 4.5, n)
        SummerSeason = rng.uniform(-1, 1, n) if icemelt_season else np.zeros(n)
        TempSnow, TempMelt = (rng.uniform(0, 2, n), rng.uniform(-1, 1, n)) if array_parameters else (1.0, 0.0)
        SnowFactor = rng.uniform(0.9, 1.4, n) if SnowFactor == 'array' else SnowFactor
        # covers up to 3000 mm: the glacier branch (> 2000 mm) is active in zones A, B and C
        covers = [np.where(rng.random(n) > 0.4, rng.uniform(0, 3000, n), 0.0) for _ in range(3)]
        args = (Tavg, Precipitation, DeltaTSnow, TempSnow, SnowFactor, TempMelt, SeasSnowMeltCoef,
                SummerSeason, 0.25)

        expected = snow_three_zone_update_reference(*args, *[c.copy() for c in covers])
        result = snow_three_zone_update(*args, *[c.copy() for c in covers])
        for name, exp, res in zip(['SnowCoverA', 'SnowCoverB', 'SnowCoverC', 'Snow', 'Rain', 'SnowMelt', 'SnowCover'],
                                  expected, result):
            assert res.dtype == np.float64, name
            assert np.array_equal(exp, res), name
        assert (covers[0] > 2000).any() and (SummerSeason != 0).any() == icemelt_season
