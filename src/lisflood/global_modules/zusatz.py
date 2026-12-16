"""

Copyright 2019 European Union

Licensed under the EUPL, Version 1.2 or as soon they will be approved by the European Commission  subsequent versions of the EUPL (the "Licence");

You may not use this work except in compliance with the Licence.
You may obtain a copy of the Licence at:

https://joinup.ec.europa.eu/sites/default/files/inline-files/EUPL%20v1_2%20EN(1).txt

Unless required by applicable law or agreed to in writing, software distributed under the Licence is distributed on an "AS IS" basis,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the Licence for the specific language governing permissions and limitations under the Licence.

"""
from __future__ import print_function, absolute_import, unicode_literals

from nine import range

from platform import system as operating_system
import time as xtime
from netCDF4 import Dataset

try:
    from netCDF4 import netcdftime
except ImportError:
    import cftime as netcdftime  # newer versions of netCDF4 don't include netcdftime

from pcraster.framework import *  # TODO fix import star
import numpy as np

from .decorators import counted
from .settings import datetoint, LisSettings, MaskInfo, MaskAreaInfo
from .errors import LisfloodError, LisfloodFileError, LisfloodWarning
from .earthkit_network import compute_gauge_zone_codes, ek_zone_cell_index


MAX_READ_TRIALS = 100 # max number of trial allowed re-read an input file: to avoid crashes due to temporary network interruptions
READ_PAUSE = 0.1      # pause (seconds) between each re-read trial over the network
try:
    NC_DATE_TYPE = netcdftime._netcdftime.datetime
except:
    NC_DATE_TYPE = netcdftime.datetime  # work-around for older versions of the netCDF4 library (< 1.2.7 ?)


project_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '../..'))


@counted
def checkmap(name, value, map_to_check, flagmap, find):
    """ Check if maps fit to the mask mamap_to_checkp
    
    :param name: key in Settings.xml containing path and name of the map to be checked as string (map name)
    :param value: name and path of the map to be checked as string
    :param map_to_check: map to be used for checking in pcraster format
    :param flagmap: flag for maps
    :param find: 
    :return: 
    """
    s = [name, value]
    if name == 'Ldd':
        maskchkareainfo = MaskAreaInfo.instance()
        maskmap = maskchkareainfo.maskmap
    else:
        maskinfo = MaskInfo.instance()
        maskmap = maskinfo.maskmap
    if flagmap:
        amap = scalar(defined(maskmap))
        try:
            smap = scalar(defined(map_to_check))
        except:
            msg = "Map: " + name + " in " + value + " does not fit"
            if name == "LZAvInflowMap":
                msg +="\nMaybe run initial run first"
            raise LisfloodError(msg)

        mvmap = maptotal(smap)
        mv = cellvalue(mvmap, 1, 1)[0]
        s.append(mv)

        less = maptotal(ifthenelse(defined(maskmap), amap - smap, scalar(0)))
        s.append(cellvalue(less, 1, 1)[0])
        less = mapminimum(scalar(map_to_check))
        s.append(cellvalue(less, 1, 1)[0])
        less = maptotal(scalar(map_to_check))
        if mv > 0:
            s.append(cellvalue(less, 1, 1)[0] / mv)
        else:
            s.append('0')
        less = mapmaximum(scalar(map_to_check))
        s.append(cellvalue(less, 1, 1)[0])
        if find > 0:
            if find == 2:
                s.append('last_Map_used')
            else:
                s.append('')

    else:
        s.append(0)
        s.append(0)
        s.append(float(map_to_check))
        s.append(float(map_to_check))
        s.append(float(map_to_check))

    # print check results
    if checkmap.called == 1:
        print("%-35s%-40s%11s%11s%11s%11s%11s" %("Name","File/Value","nonMV","MV","min","mean","max"))
    print("%-35s%-40s%11i%11i%11.2f%11.2f%11.2f" %(s[0],s[1][-39:],s[2],s[3],s[4],s[5],s[6]))
    if s[3]>0:
        checkmap.errors += 1
        warnings.warn(LisfloodWarning("WARNING! missing values for map {}".format(s[0])))

    return


class DynamicFramework(DynamicFramework):
    """
    Framework class for dynamic models.
    `userModel`
    Instance that models the :ref:`Dynamic Model Concept <dynamicModelConcept>`.
    `lastTimeStep`   Last timestep to run.
    `firstTimestep`  Sets the starting timestep of the model (optional, default is 1).
    Updated by zusatz.py
    """

    def run(self):
        """
        Run the dynamic user model.

        .. todo::
        This method depends on the filter frameworks concept. Shouldn't its run
        method call _runSuspend()?
        """
        settings = LisSettings.instance()
        binding = settings.binding
        self._atStartOfScript()
        if hasattr(self._userModel(), "resume"):
            # if self._userModel().firstTimeStep() == 1:
            # replaced this because starting date is not always the 1
            if self._userModel().firstTimeStep() == datetoint(binding['StepStart'])[0]:
                self._runInitial()
            else:
                self._runResume()
        else:
            self._runInitial()

        self._runDynamic()

        # Only execute this section while running filter frameworks.
        if hasattr(self._userModel(), "suspend") and hasattr(self._userModel(), "filterPeriod"):
            self._runSuspend()

        return 0

    """Adjusting the def _atStartOfTimeStep defined in DynamicFramework
       for a real quiet output
    """
    rquiet = False
    rtrace = False

    def _atStartOfTimeStep(self, step):
        self._userModel()._setInTimeStep(True)
        if not self.rquiet:
            if not self.rtrace:
                msg = u"#"

            else:
                msg = u"%s<time step=\"%s\">\n" % (self._indentLevel(), step)
            sys.stdout.write(msg)
            sys.stdout.flush()


class EnsKalmanFilterFramework(EnsKalmanFilterFramework):
    """
    Framework for particle filter runs
    Updated by zusatz
    """
    def _startEndOfPeriod(self, currentPeriod, lastPeriod):
        # determine start end end timestep of current period
        if currentPeriod == 0:
          #startTimestep = 1  # use first timestep instead of hardcode 1
          startTimestep = self._userModel().firstTimeStep()

          endTimestep = self._userModel()._d_filterTimesteps[currentPeriod]
        elif currentPeriod == lastPeriod:
          startTimestep = self._userModel()._d_filterTimesteps[currentPeriod -1] + 1
          endTimestep = self._d_totalTimesteps
        else:
          startTimestep = self._userModel()._d_filterTimesteps[currentPeriod - 1] + 1
          endTimestep = self._userModel()._d_filterTimesteps[currentPeriod]

        assert startTimestep <= endTimestep
        return startTimestep, endTimestep


class TimeoutputTimeseries(TimeoutputTimeseries):
    """
    Class to create pcrcalc timeoutput style timeseries
    Updated py zusatz.py
    """
    def _writeFileHeader(self, outputFilename):
        """
        writes header part of tss file
        """
        outputFile = open(outputFilename, "w")
        # header
        from .settings import LisSettings
        settings = LisSettings.instance()
        outputFile.write("timeseries {} settingsfile: {} date: {}\n".format(self._spatialDatatype.lower(),
                                                                            settings.settings_path,
                                                                            xtime.ctime(xtime.time())))
        # write number of outlets points +1
        outputFile.write(str(self._ncodesId + 1) + "\n")
        outputFile.write("timestep\n")

        for colId in range(0, self._ncodesId):
            outputFile.write(str(self._codesId[colId]) + "\n")
        outputFile.close()

    def _configureOutputFilename(self, filename):
        """
        generates filename
        appends timeseries file extension if necessary
        prepends sample directory if used in stochastic
        """

        # test if suffix or path is given
        head, tail = os.path.split(filename)

        if not re.search("\.tss", tail):
            # content,sep,comment = filename.partition("-")
            # filename = content + "Tss" + sep + comment + ".tss"
            filename = filename + ".tss"

        # for stochastic add sample directory
        if hasattr(self._userModel, "nrSamples"):
            try:
                filename = os.path.join(str(self._userModel.currentSampleNumber()), filename)
            except:
                pass

        return filename

    def _writeTssFile(self):
        """
        writing timeseries to disk
        """
        #
        option = LisSettings.instance().options
        outputFilename = self._configureOutputFilename(self._outputFilename)
        if option['EnKF']:
            if not os.path.exists(outputFilename):
                if self._writeHeader:
                   self._writeFileHeader(outputFilename)
                   outputFile = open(outputFilename, "a")
                else:
                   outputFile = open(outputFilename, "w")
            else:
                 outputFile = open(outputFilename, "a")
        else:
            if self._writeHeader:
                  self._writeFileHeader(outputFilename)
                  outputFile = open(outputFilename, "a")
            else:
                  outputFile = open(outputFilename, "w")

        assert outputFile

        start = self._userModel.firstTimeStep()
        end = self._userModel.nrTimeSteps() + 1

        for timestep in range(start, end):
            row = ""
            row += " %8g" % timestep
            if self._spatialIdGiven:
                for cellId in range(0, self._ncodesId):
                    value = self._sampleValues[timestep - start][cellId]
                    if isinstance(value, Decimal):
                        row += "           1e31"
                    else:
                        row += " %14g" % (value)
                row += "\n"
            else:
                value = self._sampleValues[timestep - start]
                if isinstance(value, Decimal):
                    row += "           1e31"
                else:
                    row += " %14g" % (value)
                row += "\n"

            outputFile.write(row)
        outputFile.close()

    def __init__(self, tssFilename, model, idMap=None, noHeader=False):
        """

        """

        if not isinstance(tssFilename, str):
            raise ValueError("timeseries output filename must be of type string. Found {} of type {}".format(tssFilename, type(tssFilename)))
        settings = LisSettings.instance()
        binding = settings.binding
        self._outputFilename = tssFilename
        self._maxId = 1
        self._ncodesId = 1
        self._spatialId = None
        self._spatialDatatype = None
        self._spatialIdGiven = False
        self._userModel = model
        self._writeHeader = not noHeader
        # array to store the timestep values
        self._sampleValues = None

        _idMap = False
        if isinstance(idMap, str) or isinstance(idMap, pcraster._pcraster.Field):
            _idMap = True

        # if header reserve rows from 1 to endstep
        # if noheader only from startstep - endstep

        if noHeader:
            nrRows = datetoint(binding['StepEnd'])[0] - datetoint(binding['StepStart'])[0] - self._userModel.firstTimeStep() + 2
        else:
            nrRows = datetoint(binding['StepEnd'])[0] - datetoint(binding['StepStart'])[0] - self._userModel.firstTimeStep() + 2

        if _idMap:
            self._spatialId = idMap
            if isinstance(idMap, str):
                self._spatialId = iterReadPCRasterMap(idMap)

            _allowdDataTypes = [
                pcraster.Nominal, pcraster.Ordinal, pcraster.Boolean]
            if self._spatialId.dataType() not in _allowdDataTypes:
                #raise Exception(
                #    "idMap must be of type Nominal, Ordinal or Boolean")
                # changed into creating a nominal map instead of bailing out
                self._spatialId = pcraster.nominal(self._spatialId)

            if self._spatialId.isSpatial():
                self._maxId, valid = pcraster.cellvalue(
                    pcraster.mapmaximum(pcraster.ordinal(self._spatialId)), 1)
                # convert to numpy array
                outletsmapnp = pcr2numpy(self._spatialId,np.nan)
                # get outlets codes from outlets map
                codesId = numpy.unique(outletsmapnp)
                # drop negative values (= missing data in pcraster map)
                codesId = codesId[codesId > 0]
                # get number of outlets points
                self._ncodesId = len(codesId)
                # prepare array to store outlets codes
                self._codesId = [-9999 for i in range(self._ncodesId)]

            else:
                self._maxId = 1
                self._codesId = [1]
                self._ncodesId = len(self._codesId)

            # cell indices of the sample locations

            # #self._sampleAddresses = []
            # for cellId in range(1, self._maxId + 1):
            # self._sampleAddresses.append(self._getIndex(cellId))
            # prepare array to store outlets points raster numbers
            self._sampleAddresses = [-9999 for i in range(self._ncodesId)]
            # init with the left/top cell - could also be 0 but then you have to catch it in
            # the sample routine and put an exeption in
            #
            # Vectorized replacement for the former per-cell loop:
            #     for cell in range(1, nrCells + 1):
            #         if pcraster.cellvalue(self._spatialId, cell)[1]:
            #             outlet_code = pcraster.cellvalue(self._spatialId, cell)[0]
            #             outlet_idx  = np.where(codesId == outlet_code)[0][0]
            #             self._codesId[outlet_idx]        = outlet_code
            #             self._sampleAddresses[outlet_idx] = cell
            # which called pcraster.cellvalue twice for EVERY cell of the (full,
            # uncropped) clone grid, once per time-series object. 
            # Optimized version to avoid the big loop:
            if self._spatialId.isSpatial():
                # 1-based row-major linear index for every grid cell
                flat_codes = outletsmapnp.ravel(order='C')
                flat_index = np.arange(1, flat_codes.size + 1, dtype=np.int64)
                valid = np.isfinite(flat_codes) & (flat_codes > 0)
                codes_valid = flat_codes[valid].astype(codesId.dtype)
                index_valid = flat_index[valid]
                # map each gauge code to its position in the sorted-unique codesId
                code_to_idx = {code: i for i, code in enumerate(codesId)}
                for code, cell in zip(codes_valid, index_valid):
                    outlet_idx = code_to_idx[code]
                    # keep the last (largest linear index) occurrence, as the
                    # original ascending-cell loop did
                    self._codesId[outlet_idx] = code
                    self._sampleAddresses[outlet_idx] = int(cell)

            self._spatialIdGiven = True

            # --- Fast 1D sampling support (see sample_compressed) -------------
            # The inherited .sample() builds a full 2D PCRaster map (via
            # decompress -> numpy2pcr) only so
            # pcraster.areaaverage(expression, spatialId) can average the value
            # over each zone and read it at the zone cell. When every
            # code (gauge, site, lake, reservoir, ...) occupies a SINGLE cell,
            # that zone-average is exactly the value at that cell, so we can
            # read it directly from the 1D
            # compressed state array and skip the map conversion entirely.
            # We precompute, per code (in _codesId order), the index into the
            # 1D compressed array; and a flag that is True only when all
            # zones are single-cell (otherwise callers must use the PCRaster
            # path to preserve the areaaverage/areamajority semantics).
            self._single_cell_fast_path_ok = False
            self._single_cell_idx = None
            if self._spatialId.isSpatial():
                try:
                    maskinfo = MaskInfo.instance()
                    maskflat = maskinfo.info.maskflat  # True = masked/outside domain
                    gauge_flat = outletsmapnp.ravel(order='C')
                    # codes at the valid (compressed) cells, in compressed order
                    gauge_compressed = gauge_flat[~maskflat]
                    # Only iterate over gauge cells (codes > 0), not ALL valid
                    # pixels. On a global grid ncomp is millions but gauges are
                    # only thousands — the old per-pixel Python loop was O(ncomp)
                    # × n_series and caused ~200 s of init overhead.
                    gauge_mask = np.isfinite(gauge_compressed) & (gauge_compressed > 0)
                    gauge_positions = np.nonzero(gauge_mask)[0]  # ascending compressed indices
                    gauge_codes_at = gauge_compressed[gauge_positions]
                    # count cells per code and keep LAST (largest) compressed index
                    code_to_comp = {}
                    counts = {}
                    for pos, c in zip(gauge_positions, gauge_codes_at):
                        counts[c] = counts.get(c, 0) + 1
                        code_to_comp[c] = int(pos)
                    all_single_cell = all(v == 1 for v in counts.values()) and len(counts) > 0
                    # also require every reported gauge code to be present in the
                    # compressed (in-domain) cells
                    idx = []
                    ok = all_single_cell
                    for code in self._codesId:
                        if code in code_to_comp:
                            idx.append(code_to_comp[code])
                        else:
                            ok = False
                            idx.append(-1)
                    if ok:
                        self._single_cell_idx = np.asarray(idx, dtype=np.int64)
                        self._single_cell_fast_path_ok = True
                    else:
                        self._single_cell_idx = None
                        self._single_cell_fast_path_ok = False
                except Exception:
                    self._single_cell_fast_path_ok = False
                    self._single_cell_idx = None

                # --- earthkit/numpy zone-mean support (useEarthkitHydro) -----
                # Zone codes over the compressed cells (0 = cell not in any zone),
                # used by earthkit_network.ek_sample_zone_means as the numpy
                # equivalent of the inherited .sample()'s
                # pcraster.areaaverage(expr, spatialId) fallback for multi-cell
                # zones or codes absent from the domain (no 2D map round-trip).
                # Checked against the engine in tests/test_earthkit_network.py.
                try:
                    if self._spatialId.isSpatial():
                        maskinfo_ek = MaskInfo.instance()
                        self._ek_zone_codes, self._ek_n_codes = (
                            compute_gauge_zone_codes(outletsmapnp,
                                                     maskinfo_ek.info.maskflat,
                                                     self._ncodesId))
                        # list of the zone cells, built once (zones never change)
                        self._ek_zone_cell_index = ek_zone_cell_index(self._ek_zone_codes,
                                                                  self._ek_n_codes)
                    else:
                        self._ek_zone_codes = None
                        self._ek_n_codes = 0
                except Exception:
                    self._ek_zone_codes = None
                    self._ek_n_codes = 0

            nrCols = self._ncodesId
            self._sampleValues = [
                [Decimal("NaN")] * nrCols for _ in [0] * nrRows]
        else:
            self._sampleValues = [[Decimal("NaN")] * 1 for _ in [0] * nrRows]

    def firstout(self,expression):
        """
        returns the first cell as output value
        """
        try:
            cellIndex = self._sampleAddresses[0]
            tmp = pcraster.areaaverage(pcraster.spatial(expression), pcraster.spatial(self._spatialId))
            value, valid = pcraster.cellvalue(tmp, cellIndex)
            if not valid:
               value = Decimal("NaN")
        except:
            value = Decimal("NaN")
        return value

    def sample_compressed(self, array_1d, cells_only=False):
        """Fast equivalent of .sample() that reads the values at the zone cells directly from the
        1D compressed state array, avoiding the decompress -> numpy2pcr full-map
        conversion.

        Only valid when self._single_cell_fast_path_ok is True, i.e. every gauge
        code occupies a single cell (so the inherited .sample()'s per-zone
        pcraster.areaaverage reduces to that cell's value). The caller
        (output.py) is responsible for checking _single_cell_fast_path_ok and
        falling back to .sample(decompress(...)) otherwise, and for using this
        path only for Scalar/Directional (areaaverage) series.

        Values are cast to float32 before storing, matching PCRaster's Scalar
        precision so the %14g tss formatting is identical to the .sample() path.
        Invalid / NaN values are stored as Decimal('NaN') (written as 1e31),
        exactly as .sample() does for an invalid cellvalue.
        With cells_only=True, array_1d already holds only the values at the
        series cells (one per code, in code order), i.e. the result of indexing
        the full array with self._single_cell_idx.
        """
        arrayRowPos = self._userModel.currentTimeStep() - self._userModel.firstTimeStep()
        # tss header datatype: the .sample() path records the expression's
        # PCRaster dataType; for the Scalar series routed here it is 'VALUESCALE.Scalar'.
        if self._spatialDatatype is None:
            self._spatialDatatype = 'VALUESCALE.Scalar'
        vals = np.asarray(array_1d, dtype=np.float32)
        row = self._sampleValues[arrayRowPos]
        # Gather all gauge values and test finiteness with two vectorized ops,
        # then do the lean per-gauge assignment. The loop stays because row[col]
        # must hold a Python float (valid) or Decimal('NaN') (invalid) so that
        # _writeTssFile can distinguish them (1e31 vs %14g) - exactly as the
        # inherited .sample() stores them.
        gathered = vals if cells_only else vals[self._single_cell_idx]
        finite = np.isfinite(gathered)
        nan = Decimal("NaN")
        for col in range(self._ncodesId):
            row[col] = float(gathered[col]) if finite[col] else nan
        # Write the tss on the final step, mirroring the inherited .sample().
        if self._userModel.currentTimeStep() == self._userModel.nrTimeSteps():
            self._writeTssFile()


#####################################################################################################################
# TOOLS TO OPEN/READ INPUT FILES ITERATIVELY, IN CASE OF NETWORK TEMPORARILY DOWN
#####################################################################################################################

def iterOpenNetcdf(file_path, error_msg, mode, **kwargs):
    """Wrapper around netCDF4.Dataset function exploiting the iterAccess class to access file_path according to the specified mode"""
    access_function = lambda path: Dataset(path, mode, **kwargs)
    return remoteInputAccess(access_function, file_path, error_msg)


def iterReadPCRasterMap(file_path, error_msg=""):
    """Wrapper around pcraster.readmap function exploiting the iterAccess class to open file_path."""
    return remoteInputAccess(pcraster.readmap, file_path, error_msg)


def iterSetClonePCR(file_path, error_msg=""):
    """Wrapper around pcraster.setclone function exploiting the iterAccess class to access file_path."""
    return remoteInputAccess(pcraster.setclone, file_path, error_msg)


def remoteInputAccess(function, file_path, error_msg):
    """
    Wrapper around the provided file access function.
    It allows re-trying the open/read operation if network is temporarily down.
    Arguments:
        function: function to be called to read/open the file.
        file_path: path of the file to be read/open.
    """
    num_trials = 1
    bad_sep = "/" if operating_system() == "Windows" else "\\"
    file_path = file_path.replace(bad_sep, os.path.sep)
    root = os.path.sep.join(file_path.split(os.path.sep)[:4])

    while num_trials <= MAX_READ_TRIALS:
        try:
            obj = function(str(file_path))
            if num_trials > 1:
                print("File {0} succesfully accessed after {1} attempts".format(file_path, num_trials))
            num_trials = MAX_READ_TRIALS + 1
        except IOError:
            if os.path.exists(root) and not os.path.exists(file_path):
                raise LisfloodFileError(file_path, error_msg)
            elif num_trials == MAX_READ_TRIALS:
                raise Exception("Cannot access file {0}!\nNetwork down for too long OR bad root directory {1}!".format(file_path, root))
            else:
                num_trials += 1
                print("Trying to access file {0}: attempt n. {1}".format(file_path, num_trials))
                xtime.sleep(READ_PAUSE)
    return obj
