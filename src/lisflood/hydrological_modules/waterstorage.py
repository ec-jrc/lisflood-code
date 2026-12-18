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
from __future__ import absolute_import, print_function

import warnings
# warnings.formatwarning = lambda msg, args, *kwargs: f'{msg}\n'

import numpy as np
from ..global_modules.add1 import loadmap
from ..global_modules.settings import LisSettings, MaskInfo
from ..global_modules.errors import LisfloodWarning
from . import HydroModule
from numba import njit
from .numba_helpers import are_float64_arrays


# Compiled expressions

def _is_float_array(a):
    return isinstance(a, np.ndarray) and a.dtype in (np.float32, np.float64)


def _water_storage_maps_expr(Theta1a, SoilDepth1a, Theta1b, SoilDepth1b, Theta2, SoilDepth2, UZ, LZ, CumInterception,
                             CumInterSealed, SnowCover, OtherFraction, ForestFraction, IrrigationFraction,
                             DirectRunoffFraction, tws_riverM, tws_oflowM, tws_lakeM, tws_reservoirM):
    tws_soil1M = ((Theta1a[0] * SoilDepth1a[0]) * OtherFraction +
                  (Theta1a[1] * SoilDepth1a[1]) * ForestFraction +
                  (Theta1a[2] * SoilDepth1a[2]) * IrrigationFraction) / 1000
    tws_soil2M = ((Theta1b[0] * SoilDepth1b[0]) * OtherFraction +
                  (Theta1b[1] * SoilDepth1b[1]) * ForestFraction +
                  (Theta1b[2] * SoilDepth1b[2]) * IrrigationFraction) / 1000
    tws_soil3M = ((Theta2[0] * SoilDepth2[0]) * OtherFraction +
                  (Theta2[1] * SoilDepth2[1]) * ForestFraction +
                  (Theta2[2] * SoilDepth2[2]) * IrrigationFraction) / 1000
    tws_soilM = tws_soil1M + tws_soil2M + tws_soil3M
    tws_groundwaterM = (UZ[0] * OtherFraction + UZ[1] * ForestFraction + UZ[2] * IrrigationFraction + LZ) / 1000
    tws_snowM = SnowCover / 1000
    tws_cumM = (CumInterception[0] * OtherFraction + CumInterception[1] * ForestFraction +
                CumInterception[2] * IrrigationFraction + CumInterSealed * DirectRunoffFraction) / 1000
    riverstor = tws_riverM + tws_oflowM
    lakestor = tws_lakeM + tws_reservoirM
    twsstor = (tws_riverM + tws_oflowM + tws_lakeM + tws_reservoirM + tws_soilM + tws_groundwaterM + tws_snowM
               + tws_cumM)
    return riverstor, lakestor, tws_soilM, tws_groundwaterM, tws_snowM, tws_cumM, twsstor


_water_storage_maps_kernel = njit(parallel=True, fastmath=False, cache=True)(_water_storage_maps_expr)


def water_storage_maps(Theta1a, SoilDepth1a, Theta1b, SoilDepth1b, Theta2, SoilDepth2, UZ, LZ, CumInterception,
                       CumInterSealed, SnowCover, OtherFraction, ForestFraction, IrrigationFraction,
                       DirectRunoffFraction, tws_riverM, tws_oflowM, tws_lakeM, tws_reservoirM):
    """ Water storage maps [m] of the model compartments: river plus overland flow, lakes plus reservoirs, soil
    (3 soil layers, weighted by the Other, Forest and Irrigation fractions of the three land uses (first axis of
    the 3-row arrays); mm -> m), groundwater (upper zone, lower zone), snow, cumulative interception (vegetation and
    sealed soil) and their total. Returns riverstor, lakestor, soilstor, gwstor, snowstor, cumstor, twsstor. """
    if (are_float64_arrays(Theta1a, SoilDepth1a, Theta1b, SoilDepth1b, Theta2, SoilDepth2, UZ, LZ, CumInterception,
                           CumInterSealed, SnowCover, OtherFraction, ForestFraction, IrrigationFraction,
                           DirectRunoffFraction, tws_riverM, tws_oflowM)
            and _is_float_array(tws_lakeM) and _is_float_array(tws_reservoirM)
            and all(a.ndim == 2 and a.shape[0] == 3 for a in (Theta1a, SoilDepth1a, Theta1b, SoilDepth1b, Theta2,
                                                               SoilDepth2, UZ, CumInterception))):
        return _water_storage_maps_kernel(Theta1a, SoilDepth1a, Theta1b, SoilDepth1b, Theta2, SoilDepth2, UZ, LZ,
                                          CumInterception, CumInterSealed, SnowCover, OtherFraction, ForestFraction,
                                          IrrigationFraction, DirectRunoffFraction, tws_riverM, tws_oflowM, tws_lakeM,
                                          tws_reservoirM)
    return _water_storage_maps_expr(Theta1a, SoilDepth1a, Theta1b, SoilDepth1b, Theta2, SoilDepth2, UZ, LZ,
                                    CumInterception, CumInterSealed, SnowCover, OtherFraction, ForestFraction,
                                    IrrigationFraction, DirectRunoffFraction, tws_riverM, tws_oflowM, tws_lakeM,
                                    tws_reservoirM)


class waterstorage(HydroModule):
    """
    # ************************************************************
    # ***** WATER STORAGE    *************************************
    # ************************************************************
    # Sum up water storage in individual compartements 
    """
    input_files_keys = {'all': []}
    module_name = 'WaterStorage'

    def __init__(self, waterstorage_variable):
        self.var = waterstorage_variable

# --------------------------------------------------------------------------
# --------------------------------------------------------------------------

    def initial(self):
        """ initial part of the water storage module
        """

        # ************************************************************
        # ***** WATER STORAGE INIT
        # ************************************************************
        settings = LisSettings.instance()
        option = settings.options
        
        # load water map and separate into maps of lake and reservoir distribution
        if (not(option['InitLisflood'])) and (option['repStorageMaps'] or option['repTWSMaps']):

            # Precompute lake extent cell indices and areas (static, don't change during simulation)
            self.var.lake_extent_cells = {}    # dict: lake_id -> flat pixel indices [int64]
            self.var.lake_extent_areas = {}    # dict: lake_id -> total grid area [m2]
            if option['simulateLakes']:
                self.var.LakeDistribution = loadmap('LakeExtent')
                lake_ids = np.unique(self.var.LakeDistribution[~np.isnan(self.var.LakeDistribution)]).astype(int)
                number_of_lakeIDs = len(lake_ids[lake_ids != 0])
                if (number_of_lakeIDs == 0):
                    warnings.warn(LisfloodWarning('LakeExtent map contains no lake IDs. Please check consistency between LakeExtent map and model domain.'))
                if self.var.LakeSitesCC.size != number_of_lakeIDs:
                    warnings.warn(LisfloodWarning('Number of lake IDs in map LakeExtent ('+str(number_of_lakeIDs)+') not equal to number of lake sites defined in map LakeSites ('+str(self.var.LakeSitesCC.size)+').'))
                lake_extent = self.var.LakeDistribution
                valid_lake_ids = set(self.var.LakeSitesCC.astype(int))  # IDs that have outlets in domain
                for n in np.unique(lake_extent[~np.isnan(lake_extent)]).astype(int):
                    if n != 0 and n in valid_lake_ids:
                        cells = np.nonzero(lake_extent == n)[0]
                        self.var.lake_extent_cells[n] = cells
                        self.var.lake_extent_areas[n] = np.nansum(self.var.PixelArea[cells])
                    elif n != 0:
                        warnings.warn(LisfloodWarning(
                            f'Lake ID {n} found in LakeExtent map but has no outlet in the domain. Skipping.'))

            # Precompute reservoir extent cell indices and areas (static)
            self.var.reservoir_extent_cells = {}
            self.var.reservoir_extent_areas = {}
            if option['simulateReservoirs']:
                self.var.ReservoirDistribution = loadmap('ReservoirExtent')
                res_ids = np.unique(self.var.ReservoirDistribution[~np.isnan(self.var.ReservoirDistribution)]).astype(int)
                number_of_reservoirIDs = len(res_ids[res_ids != 0])
                if (number_of_reservoirIDs == 0):
                    warnings.warn(LisfloodWarning('ReservoirExtent map contains no reservoir IDs. Please check consistency between ReservoirExtent map and model domain.'))
                if self.var.ReservoirSitesCC.size != number_of_reservoirIDs:
                    warnings.warn(LisfloodWarning('Number of reservoir IDs in map ReservoirExtent ('+str(number_of_reservoirIDs)+') not equal to number of reservoir sites defined in map ReservoirSites ('+str(self.var.ReservoirSitesCC.size)+').'))
                reservoir_extent = self.var.ReservoirDistribution
                valid_res_ids = set(self.var.ReservoirSitesCC.astype(int))
                for n in np.unique(reservoir_extent[~np.isnan(reservoir_extent)]).astype(int):
                    if n != 0 and n in valid_res_ids:
                        cells = np.nonzero(reservoir_extent == n)[0]
                        self.var.reservoir_extent_cells[n] = cells
                        self.var.reservoir_extent_areas[n] = np.nansum(self.var.PixelArea[cells])
                    elif n != 0:
                        warnings.warn(LisfloodWarning(
                            f'Reservoir ID {n} found in ReservoirExtent map but has no outlet in the domain. Skipping.'))

            # Precompute the cell index of each lake/reservoir outlet cell in
            # its sites map. In dynamic(), the per-site selection
            # `sites_map == n` is replaced by this precomputed index array:
            # np.nonzero(sites_map)[0][site_ids == n] is mathematically
            # identical to np.nonzero(sites_map == n)[0] for every n, so the
            # dynamic gather/scatter operand order (and therefore the float
            # bits) is unchanged; only the per-step full-grid equality scan
            # (O(grid) per site) is removed. Site ids are static: both maps
            # are frozen in reservoir.initial()/lakes.initial(), which run
            # before this module's initial().
            if option['simulateLakes']:
                lake_site_positions = np.nonzero(self.var.LakeSitesC2)[0]
                lake_site_ids = self.var.LakeSitesC2[lake_site_positions]
                self.var.lake_site_cell = {n: lake_site_positions[lake_site_ids == n]
                                           for n in self.var.lake_extent_cells}
            if option['simulateReservoirs']:
                reservoir_site_positions = np.nonzero(self.var.ReservoirSitesC)[0]
                reservoir_site_ids = self.var.ReservoirSitesC[reservoir_site_positions]
                self.var.reservoir_site_cell = {n: reservoir_site_positions[reservoir_site_ids == n]
                                                for n in self.var.reservoir_extent_cells}

# --------------------------------------------------------------------------
# --------------------------------------------------------------------------

    def dynamic(self):
        """ dynamic part of the water storage module
        """
        settings = LisSettings.instance()
        option = settings.options
        maskinfo = MaskInfo.instance()
            
        
        if (not(option['InitLisflood'])) and (option['repStorageMaps'] or option['repTWSMaps']):

            # ************************************************************
            # ***** WATER STORAGE 
            # ************************************************************
            
            # river water storage [m3]
            tws_riverM3 = self.var.TotalCrossSectionArea * self.var.ChanLength
            
            # [m3] -> [m]
            tws_riverM = tws_riverM3 / self.var.PixelArea
            
            # overlandflow water storage [m3]
            tws_oflowM3 = self.var.OFM3Direct + self.var.OFM3Forest + self.var.OFM3Other
            
            # [m3] -> [m]
            tws_oflowM = tws_oflowM3 / self.var.PixelArea
            
            # lake water storage [m3]
            tws_lakeM3 = np.zeros(tws_riverM3.shape, dtype=np.float32)
            # lake water storage [m]
            tws_lakeM = np.zeros(tws_riverM.shape, dtype=np.float32)

            if option['simulateLakes']:
                LakeArea = maskinfo.in_zero()
                np.put(LakeArea, self.var.LakeIndex, self.var.LakeAreaCC)
                tws_lakeM3 = self.var.LakeLevel * LakeArea

                # [m3] -> [m] distribute lake/river/oflow over lake areas.
                # lake_extent_cells[n] holds the static flat cell indices of
                # lake n (precomputed in initial()); gathering/scattering
                # through a sorted index array is bitwise identical to the
                # former boolean-mask selection because np.nonzero(...)[0]
                # returns the same indices in the same (ascending) order.
                # lake_site_cell[n] is the static per-site cell index of
                # LakeSitesC2, matching the former per-step selection
                # LakeSitesC2 == n exactly for every n (0 or >1 matches keep
                # the old empty-slice / multi-slice IndexError semantics,
                # unchanged). Together these remove all per-step full-grid
                # scans without changing any arithmetic or its ordering
                # (bit-identical results).
                for n, lake_cells in self.var.lake_extent_cells.items():
                    grid_area_lake = self.var.lake_extent_areas[n]
                    tws_lakeM[lake_cells] = tws_lakeM3[self.var.lake_site_cell[n]] / grid_area_lake
                    tws_riverM[lake_cells] = np.nansum(tws_riverM3[lake_cells]) / grid_area_lake
                    tws_oflowM[lake_cells] = np.nansum(tws_oflowM3[lake_cells]) / grid_area_lake
            
            # reservoir water storage [m3]
            tws_reservoirM3 = np.zeros(tws_riverM3.shape, dtype=np.float32)
            # reservoir water storage [m]
            tws_reservoirM = np.zeros(tws_riverM.shape, dtype=np.float32)

            if option['simulateReservoirs']:
                TotalReservoirStorage = maskinfo.in_zero()
                np.put(TotalReservoirStorage, self.var.ReservoirIndex, self.var.TotalReservoirStorageM3CC)
                tws_reservoirM3 = self.var.ReservoirFill * TotalReservoirStorage

                # [m3] -> [m] distribute reservoir/river/oflow over reservoir
                # areas. reservoir_extent_cells[n] holds the static flat cell
                # indices of reservoir n and reservoir_site_cell[n] the static
                # per-site cell index of ReservoirSitesC (both precomputed in
                # initial()); as for the lakes, index-array selection matches
                # the former boolean-mask / per-step equality selections
                # exactly for every n (empty-slice / multi-slice IndexError
                # semantics unchanged). This removes all per-step full-grid
                # scans without changing any arithmetic or its ordering
                # (bit-identical results).
                for n, reservoir_cells in self.var.reservoir_extent_cells.items():
                    grid_area_reservoir = self.var.reservoir_extent_areas[n]
                    tws_reservoirM[reservoir_cells] = tws_reservoirM3[self.var.reservoir_site_cell[n]] / grid_area_reservoir
                    tws_riverM[reservoir_cells] = np.nansum(tws_riverM3[reservoir_cells]) / grid_area_reservoir
                    tws_oflowM[reservoir_cells] = np.nansum(tws_oflowM3[reservoir_cells]) / grid_area_reservoir
         
            # soil water storage [mm] -> [m], groundwater storage [mm] -> [m], (uz,uzf,uzi,lz,fracforest,fracirrigated,fracother),
            # snow storage [m], cumulative interception storage [mm] and cumulative depression storage [mm] -> [m],
            # total water storage maps
            (self.var.riverstor, self.var.lakestor, self.var.soilstor, self.var.gwstor, self.var.snowstor,
             self.var.cumstor, self.var.twsstor) = water_storage_maps(
                self.var.Theta1a, self.var.SoilDepth1a, self.var.Theta1b, self.var.SoilDepth1b, self.var.Theta2,
                self.var.SoilDepth2, self.var.UZ, self.var.LZ, self.var.CumInterception, self.var.CumInterSealed,
                self.var.SnowCover, self.var.OtherFraction, self.var.ForestFraction, self.var.IrrigationFraction,
                self.var.DirectRunoffFraction, tws_riverM, tws_oflowM, tws_lakeM, tws_reservoirM)
