from lxml import etree

import os
import sys
import uuid
import shutil

from bs4 import BeautifulSoup

from lisfloodutilities.compare.nc import NetCDFComparator
from lisfloodutilities.compare.pcr import TSSComparator

from lisflood.global_modules.settings import LisSettings, Singleton
from lisflood.global_modules.errors import LisfloodError


def setoptions(settings_file, opts_to_set=None, opts_to_unset=None, vars_to_set=None):
    if isinstance(opts_to_set, str):
        opts_to_set = [opts_to_set]
    if isinstance(opts_to_unset, str):
        opts_to_unset = [opts_to_unset]

    opts_to_set = [] if opts_to_set is None else opts_to_set
    opts_to_unset = [] if opts_to_unset is None else opts_to_unset
    vars_to_set = {} if vars_to_set is None else vars_to_set
    with open(settings_file) as filetocheck:
        try:
            # Attempt to parse the XML file
            etree.parse(filetocheck)
        except etree.XMLSyntaxError as e:
            # If a syntax error is encountered, print the error and exit
            print(f"XMLSyntaxError: {e}")
            raise e

    with open(settings_file) as tpl:
        soup = BeautifulSoup(tpl, 'lxml-xml')
        for opt in opts_to_set:
            for tag in soup.find_all("setoption", {'name': opt}):
                tag['choice'] = '1'
                break
        for opt in opts_to_unset:
            for tag in soup.find_all("setoption", {'name': opt}):
                tag['choice'] = '0'
                break
        for textvar, value in vars_to_set.items():
            for tag in soup.find_all("textvar", {'name': textvar}):
                tag['value'] = value
                break

    # Generating XML settings_files on fly from template
    uid = uuid.uuid4()
    filename = os.path.join(os.path.dirname(settings_file), './{}_{}.xml'.format(os.path.basename(settings_file), uid))
    with open(filename, 'w') as dest:
        dest.write(soup.prettify())
    try:
        Singleton._instances = {}
        Singleton._current = {}
        settings = LisSettings(filename)
        options = settings.options
        for opt in opts_to_set:
            options[opt] = True
        for opt in opts_to_unset:
            options[opt] = False
    except LisfloodError as e:
        raise e
    finally:
        os.unlink(filename)
    return settings


def xdist_worker_segment():
    """Return a per-worker path segment for parallel (pytest-xdist) test runs,
    or '' when running serially.

    pytest-xdist runs each worker in its own process and exposes its id (e.g.
    'gw0', 'gw1', ...) via the PYTEST_XDIST_WORKER environment variable. Several
    tests write to fixed output directories under a shared case dir (e.g.
    'LF_ETRS89_UseCase/out/a'); different test files reuse the same names, so
    running them concurrently would clobber each other. Inserting the worker id
    into the output path gives each worker its own tree ('out/gw0/a', ...).
    When not under xdist the variable is unset and this returns '', so serial
    runs keep the exact same paths as before (no behaviour change)."""
    return os.environ.get('PYTEST_XDIST_WORKER', '')


def worker_out(*subpath):
    """Build an output-relative path that is isolated per xdist worker.

    Returns e.g. 'out/gw0/a' under xdist, or 'out/a' when serial. Use this both
    for the LISFLOOD ``PathOut`` setting (prefixed with ``$(PathRoot)/``) and
    for the matching :func:`mk_path_out` filesystem path so they stay in sync."""
    worker = xdist_worker_segment()
    parts = ['out'] + ([worker] if worker else []) + list(subpath)
    return os.path.join(*parts)


def _insert_worker_segment(path):
    """Insert the xdist worker id into a path right after its 'out' segment, so
    parallel workers get separate output trees. Serial runs (worker id '') are
    returned unchanged. Example: '.../LF_ETRS89_UseCase/out/test_results86400'
    -> '.../LF_ETRS89_UseCase/out/gw0/test_results86400' under xdist."""
    worker = xdist_worker_segment()
    if not worker:
        return path
    parts = path.split(os.sep)
    # find the last 'out' segment and insert the worker id after it, unless it
    # is already worker-scoped (idempotent).
    for i in range(len(parts) - 1, -1, -1):
        if parts[i] == 'out':
            if i + 1 < len(parts) and parts[i + 1] == worker:
                break  # already scoped
            parts.insert(i + 1, worker)
            break
    return os.sep.join(parts)


def mk_path_out(p):
    path_out = os.path.join(os.path.dirname(__file__), p)
    # Under pytest-xdist, give each worker its own subtree beneath 'out/' so
    # tests that write to identically named dirs (e.g. 'out/a', 'out/test_results86400')
    # in different files do not clobber each other when run concurrently. Serial
    # runs are unaffected (worker id is empty).
    path_out = _insert_worker_segment(path_out)
    if os.path.exists(path_out):
        shutil.rmtree(path_out)
    # Use makedirs (not mkdir) so a missing parent - e.g. when another test's
    # teardown removed the shared 'out/' directory - does not raise
    # FileNotFoundError. This makes tests independent of execution order.
    os.makedirs(path_out)
    return path_out


class ETRS89TestCase(object):
    case_dir = os.path.join(os.path.dirname(__file__), 'data', 'LF_ETRS89_UseCase')
    ref_dir = os.path.join(case_dir, 'reference')
    reference_files = {
        'dis': {
            'report_map': 'DischargeMaps',
            'report_tss': 'DisTS',
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/dis.nc'),
                'tss': os.path.join(ref_dir, 'output_reference_daily/dis.tss'),
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/dis.nc'),
                'tss': os.path.join(ref_dir, 'output_reference_6h/dis.tss'),
            },
        },
        'chanq': {
            'report_map': None,
            'report_tss': 'ChanqTS',
            '86400': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_daily/chanqWin.tss'),
            },
            '21600': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_6h/chanqWin.tss'),
            },
        },
        # 'chanqavgdt': {
        #     'report_map': None,
        #     'report_tss': 'ChanqavgdtTS',
        #     '86400': {
        #         'map': None,
        #         'tss': os.path.join(ref_dir, 'output_reference_daily/chanqavgdt.tss'),
        #     },
        #     '21600': {
        #         'map': None,
        #         'tss': os.path.join(ref_dir, 'output_reference_6h/chanqavgdt.tss'),
        #     },
        # },
        'snow': {
            'report_map': 'SnowMaps', 'report_tss': None,
            '86400': {'map': os.path.join(ref_dir, 'output_reference_snow/snow.nc'), 'tss': None},
        },
        'rain': {
            'report_map': 'RainMaps', 'report_tss': None,
            '86400': {'map': os.path.join(ref_dir, 'output_reference_snow/rain.nc'), 'tss': None},
        },
        'smelt': {
            'report_map': 'SnowMeltMaps', 'report_tss': None,
            '86400': {'map': os.path.join(ref_dir, 'output_reference_snow/smelt.nc'), 'tss': None},
        },
        'scov': {
            'report_map': 'SnowCoverMaps', 'report_tss': None,
            '86400': {'map': os.path.join(ref_dir, 'output_reference_snow/scov.nc'), 'tss': None},
        },
        'scova': {
            'report_map': 'SnowCoverAEnd', 'report_tss': None,
            '86400': {'map': os.path.join(ref_dir, 'output_reference_snow/scova.end.nc'), 'tss': None},
        },
        'scovb': {
            'report_map': 'SnowCoverBEnd', 'report_tss': None,
            '86400': {'map': os.path.join(ref_dir, 'output_reference_snow/scovb.end.nc'), 'tss': None},
        },
        'scovc': {
            'report_map': 'SnowCoverCEnd', 'report_tss': None,
            '86400': {'map': os.path.join(ref_dir, 'output_reference_snow/scovc.end.nc'), 'tss': None},
        },
        'thia': {
            'report_map': 'Theta1IrrigationState',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/thia.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/thia.nc'),
                'tss': None,
            },
        },
        'thic': {
            'report_map': 'Theta3IrrigationState',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/thic.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/thic.nc'),
                'tss': None,
            },
        },
        'thfa': {
            'report_map': 'Theta1ForestState',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/thfa.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/thfa.nc'),
                'tss': None,
            },
        },
        'thfc': {
            'report_map': 'Theta3ForestState',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/thfc.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/thfc.nc'),
                'tss': None,
            },
        },
        'tha': {
            'report_map': 'Theta1State',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/tha.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/tha.nc'),
                'tss': None,
            },
        },
        'thc': {
            'report_map': 'Theta3State',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/thc.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/thc.nc'),
                'tss': None,
            },
        },
        'lz': {
            'report_map': 'LZState',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/lz.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/lz.nc'),
                'tss': None,
            },
        },
        'TotalWS': {
            'report_map': 'TWSMaps',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/TotalWS.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/TotalWS.nc'),
                'tss': None,
            },
        },
        'GWstor': {
            'report_map': 'GWSMaps',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/GWstor.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/GWstor.nc'),
                'tss': None,
            },
        },
        'Soilstor': {
            'report_map': 'SoilSMaps',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/Soilstor.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/Soilstor.nc'),
                'tss': None,
            },
        }, 
        'Riverstor': {
            'report_map': 'RiverSMaps',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/Riverstor.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/Riverstor.nc'),
                'tss': None,
            },
        }, 
        'Lakestor': {
            'report_map': 'LakeSMaps',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/Lakestor.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/Lakestor.nc'),
                'tss': None,
            },
        }, 
        'Snowstor': {
            'report_map': 'SnowSMaps',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/Snowstor.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/Snowstor.nc'),
                'tss': None,
            },
        },
        'Cumstor': {
            'report_map': 'CumSMaps',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/Cumstor.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/Cumstor.nc'),
                'tss': None,
            },
        }, 
        'FlowMomentum': {
            'report_map': 'FlowMomMaps',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'output_reference_daily/FlowMomentum.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h/FlowMomentum.nc'),
                'tss': None,
            },
        },           
        'avgdis': {
            'report_map': 'AvgDis',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'init_daily/avgdis.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'init_6h/avgdis.nc'),
                'tss': None,
            },
        },
        'lzavin': {
            'report_map': 'LZAvInflowMap',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'init_daily/lzavin.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'init_6h/lzavin.nc'),
                'tss': None,
            },
        },
        'SeepTopToSubBAverageOtherMap': {
            'report_map': 'SeepTopToSubBAverageOtherMap',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'init_daily/SeepTopToSubBAverageOtherMap.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'init_6h/SeepTopToSubBAverageOtherMap.nc'),
                'tss': None,
            },
        },
         'SeepTopToSubBAverageForestMap': {
            'report_map': 'SeepTopToSubBAverageForestMap',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'init_daily/SeepTopToSubBAverageForestMap.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'init_6h/SeepTopToSubBAverageForestMap.nc'),
                'tss': None,
            },
        },    
           
        'SeepTopToSubBAverageIrrigationMap': {
            'report_map': 'SeepTopToSubBAverageIrrigationMap',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'init_daily/SeepTopToSubBAverageIrrigationMap.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'init_6h/SeepTopToSubBAverageIrrigationMap.nc'),
                'tss': None,
            },
        },        

        'UZForestEnd': {
            'report_map': 'UZForestEnd',
            'report_tss': None,
            '86400': {
                'map': os.path.join(ref_dir, 'init_daily/uzf.end.nc'),
                'tss': None,
            },
            '21600': {
                'map': os.path.join(ref_dir, 'init_6h/uzf.end.nc'),
                'tss': None,
            },
        },        
        'mbError': {
            'report_map': None,
            'report_tss': 'WaterMassBalanceTSS',
            '86400': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_daily/mbError.tss'),
            },
            '21600': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_6h/mbError.tss'),
            },
        },
        'mbErrorSplitRoutingM3': {
            'report_map': None,
            'report_tss': 'MassBalanceErrorSplitRoutingTSS',
            '86400': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_daily/mbErrorSplitRoutingM3.tss'),
            },
            '21600': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_6h/mbErrorSplitRoutingM3.tss'),
            },
        },
    }
    def teardown_method(self):
        settings = LisSettings.instance()
        output_dir = settings.output_dir
        if os.path.exists(output_dir):
            shutil.rmtree(output_dir)

    @classmethod
    def compare_reference(cls, variable='dis', check='map', step_length='86400', atol=0.0001, rtol=0.001):
        """
        :param variable: variable to check. Default 'dis' (Discharge)
        :param check: either 'map' or 'tss'. Default 'map'
        :param step_length: DtSec (86400 for daily and 21600 for 6h run)
        """

        settings = LisSettings.instance()
        binding = settings.binding
        reference = cls.reference_files[variable][step_length][check]

        if check == 'map':
            output_map = os.path.normpath(binding[cls.reference_files[variable]['report_map']]) + '.nc'
            comparator = NetCDFComparator(settings.maskpath, atol=atol, rtol=rtol)
            comparator.compare_files(reference, output_map)
        elif check == 'tss':
            output_tss = binding[cls.reference_files[variable]['report_tss']]
            comparator = TSSComparator(atol=atol, rtol=rtol)
            comparator.compare_files(reference, output_tss)
        # If there are differences, test fails before reaching this line (AssertionError(s) in comparator methods)
        assert True

class MCTTestCase(object):
    case_dir = os.path.join(os.path.dirname(__file__), 'data', 'LF_MCT_UseCase')
    ref_dir = os.path.join(case_dir, 'reference')
    reference_files = {
        'dis': {
            'report_map': 'DischargeMaps',
            'report_tss': 'DisTS',
            '86400-3600': {
                'map': os.path.join(ref_dir, 'output_reference_daily/dis.nc'),
                'tss': os.path.join(ref_dir, 'output_reference_daily/disX.tss'),
            },
            '21600-21600': {
                'map': os.path.join(ref_dir, 'output_reference_6h_6h/dis.nc'),
                'tss': os.path.join(ref_dir, 'output_reference_6h_6h/disX.tss'),
            },
            '21600-3600': {
                'map': os.path.join(ref_dir, 'output_reference_6h_1h/dis.nc'),
                'tss': os.path.join(ref_dir, 'output_reference_6h_1h/disX.tss'),
            },
        },
        'chanq': {
            'report_map': None,
            'report_tss': 'ChanqTS',
            '86400-3600': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_daily/chanqX.tss'),
            },
            '21600-21600': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_6h_6h/chanqX.tss'),
            },
            '21600-3600': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_6h_1h/chanqX.tss'),
            },
        },
        # 'chanqavgdt': {
        #     'report_map': None,
        #     'report_tss': 'ChanqavgdtTS',
        #     '86400-3600': {
        #         'map': None,
        #         'tss': os.path.join(ref_dir, 'output_reference_daily/chanqavgdt.tss'),
        #     },
        #     '21600-21600': {
        #         'map': None,
        #         'tss': os.path.join(ref_dir, 'output_reference_6h_6h/chanqavgdt.tss'),
        #     },
        #     '21600-3600': {
        #         'map': None,
        #         'tss': os.path.join(ref_dir, 'output_reference_6h_1h/chanqavgdt.tss'),
        #     },
        # },
        'mbError': {
            'report_map': None,
            'report_tss': 'WaterMassBalanceTSS',
            '86400-3600': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_daily/mbError.tss'),
            },
            '21600-21600': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_6h_6h/mbError.tss'),
            },
            '21600-3600': {
                'map': None,
                'tss': os.path.join(ref_dir, 'output_reference_6h_1h/mbError.tss'),
            },
        },
    }

    def teardown_method(self):
        settings = LisSettings.instance()
        output_dir = settings.output_dir
        if os.path.exists(output_dir):
            shutil.rmtree(output_dir)

    @classmethod
    def compare_reference(cls, variable='dis', check='map', step_length='86400'):
        """
        :param variable: variable to check. Default 'dis' (Discharge)
        :param check: either 'map' or 'tss'. Default 'map'
        :param step_length: DtSec (86400 for daily and 21600 for 6h run)
        """

        settings = LisSettings.instance()
        binding = settings.binding
        reference = cls.reference_files[variable][step_length][check]

        if check == 'map':
            output_map = os.path.normpath(binding[cls.reference_files[variable]['report_map']]) + '.nc'
            comparator = NetCDFComparator(settings.maskpath)
            comparator.compare_files(reference, output_map)
        elif check == 'tss':
            output_tss = binding[cls.reference_files[variable]['report_tss']]
            comparator = TSSComparator()
            comparator.compare_files(reference, output_tss)
        # If there are differences, test fails before reaching this line (AssertionError(s) in comparator methods)
        assert True
