clear @s minecraft:rotten_flesh 0 8
scoreboard players set @s tc_cd 30
scoreboard players add @s tc_rep 1
scoreboard players add Security tc_city 2
give @s emerald 2
tellraw @s {"rawtext":[{"text":"Border protected: +2 security, +1 reputation, +2 emeralds."}]}
