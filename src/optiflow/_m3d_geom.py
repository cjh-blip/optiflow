"""DIALux 室内家具 .m3d 实测 ACIS 变换后尺寸与局部原点相对质心偏移表（只读提取，共 171 条）。"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

# (category, subcategory, file) -> (size_x_m, size_y_m, size_z_m, pivot_fx, pivot_fy, min_z_m)
M3D_GEOM: Dict[Tuple[str, str, str], Tuple[float, float, float, float, float, float]] = {
    ('Buerozubehoer', '', 'Computer_t.m3d'): (0.2, 0.5, 0.4, 0.0, 0.0, 0.0),
    ('Buerozubehoer', '', 'Drucker.m3d'): (0.4938, 0.29, 0.22, 0.1355, 0.0, 0.0),
    ('Buerozubehoer', '', 'Drucker_t.m3d'): (0.5863, 0.29, 0.22, -0.03, 0.0187, 0.0),
    ('Buerozubehoer', '', 'FlipChart.m3d'): (0.8, 0.8819, 1.7725, 0.0, 0.0524, 0.0007),
    ('Buerozubehoer', '', 'FlipChart_t.m3d'): (0.8, 0.8819, 1.7725, 0.0, 0.0524, 0.0007),
    ('Buerozubehoer', '', 'Kopierer.m3d'): (0.8766, 0.46, 1.06, -0.0437, 0.1522, 0.0),
    ('Buerozubehoer', '', 'Laptop.m3d'): (0.3989, 0.3983, 0.3018, -0.0439, -0.0046, -0.015),
    ('Buerozubehoer', '', 'PC.m3d'): (0.3, 0.4721, 0.3076, 0.0, 0.0, 0.0),
    ('Buerozubehoer', '', 'PC_t.m3d'): (0.3, 0.4721, 0.3076, 0.0303, 0.3539, 0.0),
    ('Buerozubehoer', '', 'Papierkorb.m3d'): (0.3, 0.3, 0.32, 0.0, 0.0, 0.0),
    ('Buerozubehoer', '', 'TFT_Bildschirm.m3d'): (0.45, 0.15, 0.4994, 0.0, 0.5, 0.0),
    ('Buerozubehoer', '', 'TFT_Bildschirm_mit_Tastatur.m3d'): (0.45, 0.4052, 0.4994, 0.0, -0.1298, 0.0),
    ('Buerozubehoer', '', 'Telefon_t.m3d'): (0.2, 0.2, 0.02, 0.0, 0.0449, -0.0003),
    ('Moebel', 'Betten', 'Bett1_breit.m3d'): (2.08, 2.08, 0.68, 0.5, 0.4327, 0.0),
    ('Moebel', 'Betten', 'Bett1_schmal.m3d'): (2.08, 1.28, 0.68, 0.5, 0.3906, 0.0),
    ('Moebel', 'Betten', 'Bett2_breit.m3d'): (2.08, 1.84, 0.64, 0.5, 0.5, 0.0),
    ('Moebel', 'Betten', 'Bett2_schmal.m3d'): (2.08, 1.04, 0.64, 0.5, 0.5, 0.0),
    ('Moebel', 'Betten', 'Klinikbett.m3d'): (2.18, 0.96, 0.8424, 0.5, 0.0, 0.0),
    ('Moebel', 'Designklassiker\\Alvar Aalto', 'Aalto Pamio Armchair.m3d'): (0.6, 0.8681, 0.64, 0.5, 0.4999, 0.0),
    ('Moebel', 'Designklassiker\\Alvar Aalto', 'Aalto Stool 1.m3d'): (0.34, 0.34, 0.45, 0.3535, 0.3535, 0.0),
    ('Moebel', 'Designklassiker\\Gerri T. Rietveld', 'RED AND BLUE Chair.m3d'): (0.665, 0.8275, 0.8793, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Gerri T. Rietveld', 'RED AND BLUE Table.m3d'): (0.5, 0.5123, 0.6066, -0.0018, -0.004, 0.0),
    ('Moebel', 'Designklassiker\\Gerri T. Rietveld', 'ZIGZAG Chair.m3d'): (0.37, 0.4858, 0.7692, 0.5, 0.3995, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Armchair LC2 Hide.m3d'): (0.76, 0.7, 0.67, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Armchair LC2.m3d'): (0.76, 0.7, 0.67, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Armchair LC3 Hide.m3d'): (0.99, 0.73, 0.6, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Armchair LC3.m3d'): (0.99, 0.73, 0.6, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Sofa LC2 2 Hide.m3d'): (1.3, 0.7, 0.67, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Sofa LC2 2.m3d'): (1.3, 0.7, 0.67, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Sofa LC2 3 Hide.m3d'): (1.8, 0.7, 0.67, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Sofa LC2 3.m3d'): (1.8, 0.7, 0.67, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Sofa LC3 Hide.m3d'): (1.68, 0.73, 0.6, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Le Corbusier', 'Sofa LC3.m3d'): (1.68, 0.73, 0.6, 0.5, 0.5, 0.0),
    ('Moebel', 'Designklassiker\\Marcel Breuer', 'Armchair Wassily.m3d'): (0.7632, 0.7066, 0.7564, 0.4973, 0.4943, 0.0),
    ('Moebel', 'Designklassiker\\Marcel Breuer', 'Low table LACCIO1 Black.m3d'): (0.45, 0.55, 0.48, -0.5, -0.5, 0.0),
    ('Moebel', 'Designklassiker\\Marcel Breuer', 'Low table LACCIO1 White.m3d'): (0.45, 0.55, 0.48, -0.5, -0.5, 0.0),
    ('Moebel', 'Designklassiker\\Marcel Breuer', 'Low table LACCIO2 Black.m3d'): (1.36, 0.48, 0.34, 0.5, 0.4999, 0.0),
    ('Moebel', 'Designklassiker\\Marcel Breuer', 'Low table LACCIO2 White.m3d'): (1.36, 0.48, 0.34, 0.5, 0.4999, 0.0),
    ('Moebel', 'Designklassiker\\Mies van der Rohe', 'Barcelona Chair.m3d'): (0.7674, 0.7521, 0.7446, 0.4998, 0.4998, 0.0019),
    ('Moebel', 'Designklassiker\\Mies van der Rohe', 'Barcelona Low Table.m3d'): (1.02, 1.02, 0.465, 0.0, 0.0, 0.0),
    ('Moebel', 'Designklassiker\\Mies van der Rohe', 'Barcelona Stool.m3d'): (0.5954, 0.53, 0.3673, 0.4928, 0.5, 0.0),
    ('Moebel', 'Polstermoebel', '1er_Sofa.m3d'): (0.9143, 0.9, 0.7306, 0.0, 0.0, 0.0),
    ('Moebel', 'Polstermoebel', '2er_Sofa.m3d'): (0.9143, 1.8, 0.7306, 0.0, 0.0, 0.0),
    ('Moebel', 'Polstermoebel', '3er_Sofa.m3d'): (0.9143, 2.7, 0.7306, 0.0, 0.0, 0.0),
    ('Moebel', 'Polstermoebel', 'Blocksofa_links.m3d'): (0.9, 0.9, 0.56, 0.5006, 0.5017, 0.0),
    ('Moebel', 'Polstermoebel', 'Blocksofa_mitte.m3d'): (0.9, 0.9, 0.56, 0.5, 0.4996, 0.0),
    ('Moebel', 'Polstermoebel', 'Blocksofa_rechts.m3d'): (0.9, 0.9, 0.56, 0.4998, 0.5, 0.0),
    ('Moebel', 'Polstermoebel', 'Chilloutstuhl.m3d'): (0.6412, 0.6517, 0.6964, 0.0, 0.0, 0.0),
    ('Moebel', 'Polstermoebel', 'Polsterstuhl.m3d'): (0.51, 0.7329, 0.9216, 0.0, 0.0, 0.0),
    ('Moebel', 'Polstermoebel', 'Sessel_kubisch.m3d'): (0.62, 0.6799, 0.76, 0.0, 0.0, 0.0),
    ('Moebel', 'Polstermoebel', 'Sofa_breit.m3d'): (2.04, 0.8617, 0.8006, 0.0, -0.0074, 0.0),
    ('Moebel', 'Polstermoebel', 'Sofa_schmal.m3d'): (1.9403, 0.7802, 0.8035, -0.0007, 0.0168, -0.0003),
    ('Moebel', 'Regale', '100x200_Quadrat.m3d'): (1.0, 0.32, 2.0, 0.5, -0.5, 0.0),
    ('Moebel', 'Regale', '100x30_haengend.m3d'): (1.0, 0.3, 0.5, 0.5, -0.5, 1.2),
    ('Moebel', 'Regale', '110x120_Bueroregal.m3d'): (1.1, 0.45, 1.2, 0.5, -0.5003, 0.0),
    ('Moebel', 'Regale', '110x200_Bueroregal.m3d'): (1.1, 0.65, 2.0, 0.4998, -0.5008, 0.0),
    ('Moebel', 'Regale', '120x120_einseitig.m3d'): (1.2, 0.4, 1.19, 0.5, -0.501, 0.0),
    ('Moebel', 'Regale', '120x120_zweiseitig.m3d'): (1.2, 0.4, 1.19, 0.5, -0.5004, 0.0),
    ('Moebel', 'Regale', '120x230_einseitig.m3d'): (1.2, 0.4, 2.3, 0.5, -0.4998, 0.0),
    ('Moebel', 'Regale', '120x230_zweiseitig.m3d'): (1.2, 0.4, 2.3, 0.5, -0.4988, 0.0),
    ('Moebel', 'Regale', '130x130_Bueroregal.m3d'): (1.3, 0.61, 1.3, 0.5, -0.5, 0.0),
    ('Moebel', 'Regale', '130x200_Bueroregal.m3d'): (1.3, 0.61, 2.0, 0.5, -0.4996, 0.0),
    ('Moebel', 'Regale', '160x220_Designregal.m3d'): (1.6, 0.4, 2.2, 0.4998, -0.5029, 0.0),
    ('Moebel', 'Regale', '200x120_Designraumteiler.m3d'): (2.0, 0.4, 1.2, 0.5, -0.5, 0.0),
    ('Moebel', 'Regale', '200x30_haengend.m3d'): (2.0, 0.3, 0.5, 0.5, -0.5, 1.2),
    ('Moebel', 'Regale', '80x120_einseitig.m3d'): (0.8, 0.4, 1.19, 0.5, -0.5009, 0.0),
    ('Moebel', 'Regale', '80x120_zweiseitig.m3d'): (0.8, 0.4, 1.19, 0.5, -0.499, 0.0),
    ('Moebel', 'Regale', '80x230_einseitig.m3d'): (0.8, 0.4, 2.3, 0.5, -0.5005, 0.0),
    ('Moebel', 'Regale', '80x230_zweiseitig.m3d'): (0.8, 0.4, 2.3, 0.5, -0.5003, 0.0),
    ('Moebel', 'Regale', '80x30_haengend.m3d'): (0.8, 0.3, 0.5, 0.475, -0.5, 1.18),
    ('Moebel', 'Schraenke', '110x200_2Tueren.m3d'): (1.1, 0.52, 2.0, 0.5, -0.5297, 0.0),
    ('Moebel', 'Schraenke', '120x200_2Tueren.m3d'): (1.2, 0.5, 2.0, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '160x110_Schiebetueren.m3d'): (1.6, 0.47, 1.1, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '160x75_Schiebetueren.m3d'): (1.6, 0.47, 0.75, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '40x60_Graphis.m3d'): (0.4, 0.6, 0.64, 0.4999, -0.5001, 0.0002),
    ('Moebel', 'Schraenke', '40x60_Nomos.m3d'): (0.4, 0.6, 0.64, 0.5, -0.5, 0.0002),
    ('Moebel', 'Schraenke', '50x110_offen.m3d'): (0.5, 0.58, 1.07, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '50x210_Tuer_li.m3d'): (0.5, 0.64, 2.1, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '50x210_Tuer_re.m3d'): (0.5, 0.64, 2.1, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '50x210_offen.m3d'): (0.5, 0.58, 2.1, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '94x107_Graphis.m3d'): (0.94, 0.51, 1.07, 0.5, -0.4999, 0.0),
    ('Moebel', 'Schraenke', '94x107_Nomos.m3d'): (0.94, 0.51, 1.07, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '94x140_2Tueren.m3d'): (0.94, 0.47, 1.4, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '94x140_Graphis.m3d'): (0.94, 0.51, 1.4, 0.5, -0.4999, 0.0),
    ('Moebel', 'Schraenke', '94x140_Nomos.m3d'): (0.94, 0.51, 1.4, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '94x51_Nomos.m3d'): (0.94, 0.51, 0.75, 0.5, -0.5, 0.0),
    ('Moebel', 'Schraenke', '94x75_Graphis.m3d'): (0.94, 0.51, 0.75, 0.5, -0.4999, 0.0),
    ('Moebel', 'Stuehle', 'Barstuhl.m3d'): (0.4424, 0.4864, 0.9359, 0.0, 0.0, 0.0),
    ('Moebel', 'Stuehle', 'Buerostuhl1.m3d'): (0.6133, 0.5298, 0.888, 0.0, 0.0, 0.0),
    ('Moebel', 'Stuehle', 'Buerostuhl2.m3d'): (0.5704, 0.57, 0.93, 0.0, 0.0, -0.0001),
    ('Moebel', 'Stuehle', 'Drehstuhl1.m3d'): (0.6428, 0.6113, 1.1098, 0.0, -0.0456, 0.0),
    ('Moebel', 'Stuehle', 'Drehstuhl2.m3d'): (0.569, 0.6213, 0.9214, 0.0, 0.0, 0.0),
    ('Moebel', 'Stuehle', 'Drehstuhl3.m3d'): (0.569, 0.6213, 0.9214, 0.0, 0.0, 0.0),
    ('Moebel', 'Stuehle', 'Freischwinger.m3d'): (0.41, 0.497, 0.7988, 0.0, 0.0, 0.0094),
    ('Moebel', 'Stuehle', 'Lounge.m3d'): (0.6701, 1.5339, 0.8575, 0.0, 0.0, 0.0001),
    ('Moebel', 'Stuehle', 'Warten_2fach.m3d'): (0.9984, 0.5787, 0.7892, 0.5, -0.0438, 0.0),
    ('Moebel', 'Stuehle', 'Warten_3fach.m3d'): (1.4984, 0.5787, 0.7892, 0.5, -0.0438, 0.0),
    ('Moebel', 'Stuehle', 'einfacher_Stuhl.m3d'): (0.42, 0.5008, 0.886, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '100x60_standard.m3d'): (1.0, 0.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '100x80_standard.m3d'): (1.0, 0.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '120x140_delta.m3d'): (1.4, 1.2, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '120x60_delta.m3d'): (0.6, 1.2, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '120x60_standard.m3d'): (1.2, 0.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '120x80_delta.m3d'): (0.8, 1.2, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '120x80_standard.m3d'): (1.2, 0.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '140x60_delta.m3d'): (0.6, 1.4, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '140x60_kubisch.m3d'): (0.6, 1.4, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '140x60_standard.m3d'): (1.4, 0.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '140x80_delta.m3d'): (0.8, 1.4, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '140x80_kubisch.m3d'): (0.8, 1.4, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '140x80_standard.m3d'): (1.4, 0.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '160x60_delta.m3d'): (0.6, 1.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '160x60_kubisch.m3d'): (0.6, 1.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '160x60_standard.m3d'): (1.6, 0.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '160x80_a_beine.m3d'): (0.8, 1.5992, 0.75, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '160x80_delta.m3d'): (0.8, 1.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '160x80_kubisch.m3d'): (0.8, 1.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '160x80_standard.m3d'): (1.6, 0.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '180x60_delta.m3d'): (0.6, 1.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '180x60_kubisch.m3d'): (0.6, 1.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '180x60_standard.m3d'): (1.8, 0.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '180x80_delta.m3d'): (0.8, 1.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '180x80_kubisch.m3d'): (0.8, 1.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '180x80_standard.m3d'): (1.8, 0.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '200x100_Konferenz.m3d'): (2.0, 1.0, 0.715, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '200x100_a_beine.m3d'): (0.8, 1.9992, 0.75, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '200x80_a_beine.m3d'): (0.8, 1.9992, 0.75, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '200x80_delta.m3d'): (0.8, 2.0, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '45x55_oval.m3d'): (0.546, 0.4253, 0.5145, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '60x120_couch.m3d'): (0.6001, 1.2, 0.318, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '60x60_couch.m3d'): (0.6001, 0.6, 0.318, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '60x60_standard.m3d'): (0.6, 0.6, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '60x90_couch.m3d'): (0.6001, 0.9, 0.318, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '62x80_oval.m3d'): (0.8026, 0.6252, 0.52, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '75_bistro_rund.m3d'): (0.75, 0.7693, 0.725, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '75x75_bistro_quadrat.m3d'): (0.75, 0.75, 0.725, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', '80x80_standard.m3d'): (0.8, 0.8, 0.72, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', 'Container_gross.m3d'): (0.44, 0.82, 0.7, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische', 'Container_klein.m3d'): (0.44, 0.82, 0.5, 0.0, 0.0, 0.0),
    ('Moebel', 'Tische\\Eckschreibtische', 'Eckschreibtisch links.m3d'): (2.4, 1.6, 0.72, -0.0586, 0.0664, 0.0005),
    ('Moebel', 'Tische\\Eckschreibtische', 'Eckschreibtisch rechts.m3d'): (2.4, 1.6, 0.72, -0.0573, -0.0625, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P1+3quarters.m3d'): (2.8, 1.6, 0.7503, -0.5, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P1+3quartersdx.m3d'): (2.8, 1.6, 0.7503, 0.5, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P1+M1dx.m3d'): (2.0, 1.9999, 0.7499, -0.5, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P1.m3d'): (2.0, 0.8, 0.7499, 0.5, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P14.m3d'): (2.2, 0.8, 0.7497, 0.3182, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P15.m3d'): (1.6, 0.8, 0.75, 0.25, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P2+3quarters.m3d'): (2.4, 1.6, 0.75, 0.5, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P2+3quartersdx.m3d'): (2.4, 1.6, 0.75, 0.5, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P2+M2.m3d'): (1.6, 1.6, 0.75, 0.4999, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P2+M2dx.m3d'): (1.6001, 1.5999, 0.75, -0.5, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P2.m3d'): (1.6, 0.8, 0.75, 0.4999, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P4+P1.m3d'): (1.6, 3.6, 0.7505, 0.5, 0.5, 0.0),
    ('Moebel', 'Tische\\Graphis', 'Tisch_P4+P2.m3d'): (1.6, 3.2001, 0.7505, 0.5, 0.5, 0.0),
    ('Moebel', 'Tische\\Nomos_detailliert', '200X100_linker_Container.m3d'): (2.0, 1.0071, 0.758, 0.0, -0.0035, -0.0003),
    ('Moebel', 'Tische\\Nomos_detailliert', '200X100_rechter_Container.m3d'): (2.0, 1.0071, 0.758, 0.0, 0.0035, -0.0003),
    ('Moebel', 'Tische\\Nomos_detailliert', '200X60_linker_Container.m3d'): (2.0, 0.605, 0.758, 0.0, -0.0041, 0.0),
    ('Moebel', 'Tische\\Nomos_detailliert', '200X80_linker_Container.m3d'): (2.0, 0.804, 0.758, 0.0, -0.0025, 0.0),
    ('Moebel', 'Tische\\Nomos_detailliert', '200X80_rechter_Container.m3d'): (2.0, 0.804, 0.758, 0.0005, -0.0025, 0.0),
    ('Moebel', 'Tische\\Nomos_detailliert', 'Container_Nomos.m3d'): (0.4, 0.585, 0.698, 0.0, -0.0214, 0.0),
    ('Moebel', 'Tische\\Zeichentische', '160x80_technisch.m3d'): (0.6, 1.6, 1.7139, 0.5, -0.4999, 0.0),
    ('Moebel', 'Tische\\Zeichentische', '200x100_ohne_Lineal.m3d'): (0.6, 1.9992, 1.8357, 0.487, -0.5001, 0.0),
    ('Moebel', 'Tische\\Zeichentische', '200x100_technisch.m3d'): (0.6, 2.0, 1.8988, 0.0, -0.5, -0.0004),
    ('Moebel', 'Tische\\Zeichentische', '200x80_technisch.m3d'): (0.6, 2.0, 1.7147, 0.4993, -0.5, 0.0),
    ('Moebel', 'Werkbaenke', 'Modell1_150x75.m3d'): (1.5, 0.75, 0.85, 0.0, 0.0, 0.0),
    ('Moebel', 'Werkbaenke', 'Modell2_200x75.m3d'): (2.0, 0.75, 0.85, 0.0, 0.0, 0.0),
    ('Moebel', 'Werkbaenke', 'Modell3_150x75.m3d'): (1.5, 0.75, 0.85, 0.0, 0.0, 0.0),
    ('Moebel', 'Werkbaenke', 'Modell4_200x75.m3d'): (2.0, 0.75, 0.85, 0.0, 0.0, 0.0),
    ('Moebel', 'Werkbaenke', 'Modell5_270x110.m3d'): (2.7, 1.1, 1.0, 0.0, 0.2273, 0.0),
    ('Moebel', 'Werkbaenke', 'Schraubstock.m3d'): (0.1872, 0.4, 0.45, 0.0, 0.0, 0.0),
    ('Moebel', 'Werkbaenke', 'Werkstatt.m3d'): (2.378, 1.1, 2.15, 0.0, 0.0, 0.0),
}


def get_m3d_geom(
    category: str,
    subcategory: str,
    file_name: str,
) -> Optional[Tuple[float, float, float, float, float, float]]:
    """返回 (.m3d 变换后) 局部尺寸、质心相对局部原点的归一化偏移 (fx, fy) 与底面 min_z_m。"""
    return M3D_GEOM.get((category, subcategory, file_name))


def wall_facing_rotation_z(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    room_polygon: Optional[List[List[float]]],
    default_rot_z: float,
) -> float:
    """对背板在局部 +Y（正面朝 -Y）的单面柜/架，依据最近墙体判定 0°/90°/180°/270° 朝内方向。"""
    if not room_polygon or len(room_polygon) < 3:
        return default_rot_z
    w, length = x1 - x0, y1 - y0
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    n = len(room_polygon)
    segs = [
        (float(room_polygon[i][0]), float(room_polygon[i][1]),
         float(room_polygon[(i + 1) % n][0]), float(room_polygon[(i + 1) % n][1]))
        for i in range(n)
    ]
    if w >= length:
        dist_n, dist_s = float("inf"), float("inf")
        for ax, ay, bx, by in segs:
            if abs(ay - by) < 0.08 and max(ax, bx) >= x0 - 0.15 and min(ax, bx) <= x1 + 0.15:
                yw = (ay + by) / 2.0
                if yw >= cy - 0.05:
                    dist_n = min(dist_n, abs(yw - y1))
                if yw <= cy + 0.05:
                    dist_s = min(dist_s, abs(y0 - yw))
        return 180.0 if dist_s < dist_n - 0.05 else 0.0
    dist_w, dist_e = float("inf"), float("inf")
    for ax, ay, bx, by in segs:
        if abs(ax - bx) < 0.08 and max(ay, by) >= y0 - 0.15 and min(ay, by) <= y1 + 0.15:
            xw = (ax + bx) / 2.0
            if xw <= cx + 0.05:
                dist_w = min(dist_w, abs(x0 - xw))
            if xw >= cx - 0.05:
                dist_e = min(dist_e, abs(xw - x1))
    return 270.0 if dist_e < dist_w - 0.05 else 90.0


def compute_placement_pos(
    center_m: List[float],
    rot_z_deg: float,
    target_dims_m: List[float],
    pivot_fx: float,
    pivot_fy: float,
) -> List[float]:
    """将几何中心转换为 DIALux 局部原点 CoordSys3D.origin，使旋转缩放后世界包围盒中心对齐 center_m。"""
    rad = math.radians(rot_z_deg)
    c, s = math.cos(rad), math.sin(rad)
    clx = pivot_fx * target_dims_m[0]
    cly = pivot_fy * target_dims_m[1]
    rx = clx * c - cly * s
    ry = clx * s + cly * c
    return [round(center_m[0] - rx, 4), round(center_m[1] - ry, 4), center_m[2]]
