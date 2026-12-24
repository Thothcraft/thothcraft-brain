scoreboard players set Ready tc_city 1
scoreboard players set Clock tc_city 0
scoreboard players set Cycle tc_city 0
scoreboard players set Day tc_city 1
scoreboard players set Food tc_city 48
scoreboard players set Treasury tc_city 30
scoreboard players set Security tc_city 8
scoreboard players set Price tc_city 1
scoreboard players set Event tc_city 0
scoreboard players set Vault tc_city 0
scoreboard players set ThreatSpawned tc_city 0
scoreboard players set Gate_front tc_city 0
scoreboard players set Gate_court tc_city 0
scoreboard players set Gate_district tc_city 0
scoreboard players set Gate_citadel tc_city 0
scoreboard players set Gate_inner tc_city 0
scoreboard players set Gate_north_outer tc_city 0
scoreboard players set Gate_north_inner tc_city 0
scoreboard players set Gate_west_outer tc_city 0
scoreboard players set Gate_west_inner tc_city 0
scoreboard players set Gate_east_inner tc_city 0
scoreboard players set Gate_east_outer tc_city 0
tickingarea add -4 -54 198 4 -54 216 tc_front true
tickingarea add -4 -54 134 4 -54 134 tc_district true
tickingarea add -4 -54 -56 4 -54 -27 tc_citadel true
tickingarea add -4 -54 -312 4 -54 -312 tc_vault true
tickingarea add -4 -54 -234 4 -54 -204 tc_north true
tickingarea add -104 -54 -134 -74 -54 -126 tc_west true
tickingarea add 74 -54 -134 104 -54 -126 tc_east true
setworldspawn 0 -54 244
tp @a 0 -54 244
tellraw @a {"rawtext":[{"text":"City complete. Follow the processional avenue. /function city/help for mechanics."}]}
