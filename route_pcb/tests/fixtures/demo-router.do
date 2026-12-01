# Synthetic routing rules used by the RoutePCB tests.
bestsave off
grid via 0,0039
grid wire 0,0039
define (class Signal SIG GND)
circuit class Signal (use_via VIA)
rule class Signal (width 8)
rule class Signal (clearance 8)
define (class Power VCC)
circuit class Power (use_via VIA)
rule class Power (width 11,9948)
rule class Power (clearance 8)
set pad_wire_necking on
select all nets
unselect net VCC
bus diagonal
route 20
clean 2
route 25 16
clean 2
filter 5
recorner diagonal
