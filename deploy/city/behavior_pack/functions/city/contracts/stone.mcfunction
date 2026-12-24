clear @s minecraft:sandstone 0 16
scoreboard players set @s tc_cd 30
scoreboard players add @s tc_rep 1
scoreboard players add Treasury tc_city 3
give @s emerald 1
tellraw @s {"rawtext":[{"text":"Masons stocked: +3 treasury, +1 reputation, +1 emerald."}]}
