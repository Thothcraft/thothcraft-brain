clear @s minecraft:book 0 1
scoreboard players set @s tc_cd 30
scoreboard players add @s tc_rep 1
scoreboard players add Treasury tc_city 1
give @s emerald 1
execute if score Event tc_city matches 2 run give @s emerald 1
tellraw @s {"rawtext":[{"text":"Archive expanded: +1 treasury, +1 reputation, emerald reward."}]}
