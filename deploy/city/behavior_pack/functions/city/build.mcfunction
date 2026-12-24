scoreboard objectives add tc_city dummy
scoreboard objectives add tc_rep dummy "City Reputation"
scoreboard objectives add tc_cd dummy
execute unless score Ready tc_city matches 1 unless score BuildStep tc_city matches 0.. run function city/start
execute if score Ready tc_city matches 1 run tellraw @s {"rawtext":[{"text":"The city is already built. Use /function city/status."}]}
execute if score BuildStep tc_city matches 1.. if score Ready tc_city matches 0 run tellraw @s {"rawtext":[{"text":"Construction already started. If interrupted use /function city/resume."}]}
