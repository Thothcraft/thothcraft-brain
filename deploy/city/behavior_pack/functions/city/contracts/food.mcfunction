clear @s minecraft:wheat 0 16
scoreboard players set @s tc_cd 30
scoreboard players add @s tc_rep 1
scoreboard players add Food tc_city 12
execute if score Price tc_city matches 1 run give @s emerald 1
execute if score Price tc_city matches 2 run give @s emerald 2
execute if score Price tc_city matches 3 run give @s emerald 3
tellraw @s {"rawtext":[{"text":"Granary stocked: +12 food, +1 reputation. Market-rate emeralds paid."}]}
