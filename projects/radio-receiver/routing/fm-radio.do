# PcbGpt routing rules
unit mm
grid wire 0.159
grid via 0.159
bestsave off
define (class route_1 "VSYS" "+3V0" "GND")
circuit class route_1 (use_via "via_standard")
rule class route_1 (width 0.5) (clearance 0.25)
define (class route_2 "I2C_SDA" "I2C_SCL" "TUNE_DN" "TUNE_UP" "VOL_DN" "VOL_UP")
circuit class route_2 (use_via "via_standard")
rule class route_2 (width 0.28) (clearance 0.25)
define (class route_3 "FM_ANT")
circuit class route_3 (use_via "via_standard")
rule class route_3 (width 0.34) (clearance 0.25)
define (class route_4 "AF_L" "AF_R" "HP_L" "HP_R")
circuit class route_4 (use_via "via_standard")
rule class route_4 (width 0.3) (clearance 0.25)
select all nets
route 20
