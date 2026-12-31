-- Execute only whitelisted native AI stance promotions. Never execute model code.
local root = __BRIDGE_PATH__
local game = consul._game()
local model = game:model()
local turn = model:turn_number()
local ticket = r2ai_pending
assert(ticket and not ticket.consumed and ticket.turn == turn, "Export a fresh snapshot first")
local file = assert(io.open(root .. "/orders.tsv", "r"))
local header = file:read("*l")
local requested = {}
for line in file:lines() do
    local actor,target,stance = line:match("^([%w_]+)\t([%w_]+)\t(-?%d+)$")
    requested[#requested+1] = {actor=actor,target=target,stance=tonumber(stance)}
end
file:close()
assert(header == "R2AI1\t" .. turn .. "\t" .. ticket.token, "Stale or unrelated orders")
local active, used = {}, {}
local factions = model:world():faction_list()
for i=0,factions:num_items()-1 do
    local f = factions:item_at(i)
    if f:name() ~= "rebels" and f:region_list():num_items() > 0 then active[f:name()] = f end
end
-- Bound by the actual game roster, not a fixed faction-count limit.
local active_ai_count = 0
for _,f in pairs(active) do
    if not f:is_human() then active_ai_count = active_ai_count + 1 end
end
assert(#requested <= active_ai_count, "More orders than active AI factions")
for _,order in ipairs(requested) do
    local a,b,s = order.actor,order.target,order.stance
    assert(a and b and a ~= b and active[a] and active[b], "Invalid faction")
    assert(not active[a]:is_human() and not used[a], "Human actor or duplicate")
    assert(s == -2 or s == -1 or s == 1 or s == 2, "Invalid stance")
    assert(active[a]:faction_attitudes()[b] ~= nil, "Target not known to actor")
    used[a] = true
end
-- Mark consumed before sending any calls: a partial failure is not retried blindly.
ticket.consumed = true
for _,order in ipairs(requested) do
    game:cai_strategic_stance_manager_promote_specified_stance_towards_target_faction_by_number(
        order.actor, order.target, order.stance)
    consul.console.write("R2AI requested stance " .. order.stance .. ": " .. order.actor .. " -> " .. order.target)
end
consul.console.write("R2AI sent " .. #requested .. " requests; game outcomes are not guaranteed.")
