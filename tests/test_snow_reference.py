"""
Snow module test against stored reference maps.
The ETRS89 use case is run daily from 25/07/2016 06:00 to 29/07/2016 06:00 (5 steps, ice-melt season),
starting from a synthetic snow cover in the elevation zones A, B and C stored in the reference directory
(3000 * r, 2600 * r and 2300 * r mm, with r = ElevationStD / max(ElevationStD)). The highest cells exceed
the 2000 mm threshold of the glacier transport A -> B -> C, and low-r cells run out of snow.
Reported snow, rain, snow melt and snow cover maps and the end-of-run zone covers are compared with the
stored NetCDF files.
"""
from __future__ import absolute_import, print_function
import os
import netCDF4
import numpy as np
from lisflood.main import lisfloodexe
from .test_utils import setoptions, mk_path_out, ETRS89TestCase
class TestSnow(ETRS89TestCase):
    case_dir = os.path.join(os.path.dirname(__file__), 'data', 'LF_ETRS89_UseCase')
    # Ensure the shared 'out/' exists without wiping it (would clobber other tests).
    os.makedirs(os.path.join(case_dir, 'out'), exist_ok=True)
    settings_file = os.path.join(case_dir, 'settings/snow.xml')
    snow_dir = os.path.join(ETRS89TestCase.ref_dir, 'output_reference_snow')
    def run(self):
        output_dir = mk_path_out(os.path.join(self.case_dir, 'out/test_snow'))
        settings = setoptions(self.settings_file,
                              opts_to_set=('repSnowMaps', 'repSnowCoverMaps', 'repSnowMeltMaps',
                                           'repRainMaps', 'repEndMaps'),
                              vars_to_set={'StepStart': '25/07/2016 06:00',
                                           'StepEnd': '29/07/2016 06:00',
                                           'DtSec': '86400',
                                           'PathOut': output_dir,
                                           'PathInit': os.path.join(self.ref_dir, 'init_daily'),
                                           'SnowCoverAInitValue': os.path.join(self.snow_dir, 'scova'),
                                           'SnowCoverBInitValue': os.path.join(self.snow_dir, 'scovb'),
                                           'SnowCoverCInitValue': os.path.join(self.snow_dir, 'scovc')})
        lisfloodexe(settings)
    def test_snow_daily(self):
        with netCDF4.Dataset(os.path.join(self.snow_dir, 'scova.nc')) as ds:
            assert np.ma.max(ds['scova'][:]) > 2000.0
        self.run()
        for variable in ('snow', 'rain', 'smelt', 'scov', 'scova', 'scovb', 'scovc'):
            self.compare_reference(variable, check='map', step_length='86400', atol=1e-6, rtol=1e-5)
