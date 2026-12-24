tellraw @s {"rawtext":[{"text":"Day: "},{"score":{"name":"Day","objective":"tc_city"}},{"text":"  |  "},{"text":"Food: "},{"score":{"name":"Food","objective":"tc_city"}},{"text":"  |  "},{"text":"Treasury: "},{"score":{"name":"Treasury","objective":"tc_city"}},{"text":"  |  "},{"text":"Security: "},{"score":{"name":"Security","objective":"tc_city"}},{"text":"  |  "},{"text":"Price: "},{"score":{"name":"Price","objective":"tc_city"}}]}
execute if score Event tc_city matches 0 run tellraw @s {"rawtext":[{"text":"Event: Calm trade."}]}
execute if score Event tc_city matches 1 run tellraw @s {"rawtext":[{"text":"Event: Drought; food supply contracts."}]}
execute if score Event tc_city matches 2 run tellraw @s {"rawtext":[{"text":"Event: Festival; archive donations rewarded."}]}
execute if score Event tc_city matches 3 run tellraw @s {"rawtext":[{"text":"Event: Border threat; guards needed."}]}
