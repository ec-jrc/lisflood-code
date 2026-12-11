"""
The forcing arrays seen by the model (Tavg, Precipitation, ETRef, ESRef, EWRef) have the model dtype
(float64 by default, float32 with modelPrecision=float32), whatever dtype is stored in the NetCDF
forcing files. The forcing files of the test case are stored as float32.
"""
import os

import numpy as np
import pytest

from lisflood.global_modules.parallelization import set_model_dtype
from lisflood.hydrological_modules.readmeteo import readmeteo
from lisflood.main import lisfloodexe
from .test_utils import setoptions

CASE_DIR = os.path.join(os.path.dirname(__file__), 'data', 'LF_ETRS89_UseCase')
SETTINGS = os.path.join(CASE_DIR, 'settings', 'base.xml')
FORCING = ('Tavg', 'Precipitation', 'ETRef', 'ESRef', 'EWRef')


class TestForcingDtype(object):
    @pytest.mark.parametrize('precision, expected', [('float64', np.float64), ('float32', np.float32)])
    def test_forcing_has_model_dtype(self, monkeypatch, tmp_path, precision, expected):
        seen = []
        dynamic = readmeteo.dynamic

        def recording_dynamic(self):
            dynamic(self)
            seen.append({name: getattr(self.var, name).dtype for name in FORCING})

        monkeypatch.setattr(readmeteo, 'dynamic', recording_dynamic)
        settings = setoptions(SETTINGS, vars_to_set={'PathOut': str(tmp_path),
                                                     'StepStart': '25/07/2016 06:00',
                                                     'StepEnd': '26/07/2016 06:00'})
        settings.binding['modelPrecision'] = precision
        try:
            lisfloodexe(settings)
        finally:
            set_model_dtype(np.float64)
        assert seen
        for dtypes in seen:
            assert all(dtype == expected for dtype in dtypes.values()), dtypes
