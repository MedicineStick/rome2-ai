-- Execute only validated actions, never arbitrary model-generated code.
-- Treaty offers are custom Scriptum offers, not native diplomacy popups.
local root = __BRIDGE_PATH__
local game = consul._game()
local model = game:model()
local turn = model:turn_number()
local ticket = r2ai_pending
assert(ticket and not ticket.consumed and ticket.turn == turn, "Export a fresh snapshot first")
local version = ticket.version or "R2AI1"
-- Persist execution evidence even when the Scriptum console is not open.
-- An engine command returning is not proof that a treaty changed.
local function clean(value)
    return tostring(value):gsub("[\t\r\n]", " ")
end
local function execution_log(message)
    pcall(function()
        local file = io.open(root .. "/lifecycle.log", "a")
        if file then
            file:write(tostring(os.time()), " Apply turn ", tostring(turn), " token ",
                       ticket.token, " ", clean(message), "\n")
            file:close()
        end
    end)
end
local function receipt(status, detail)
    execution_log(status .. ": " .. clean(detail))
    pcall(function()
        local path = root .. "/apply_receipt.tsv"
        local file = assert(io.open(path .. ".tmp", "w"))
        file:write(version, "\t", tostring(turn), "\t", ticket.token,
                   "\t", status, "\t", clean(detail), "\n")
        file:close()
        assert(os.rename(path .. ".tmp", path))
    end)
end
local function apply_batch()
local file = assert(io.open(root .. "/orders.tsv", "r"))
local header = file:read("*l")
local requested, global_orders = {}, {}
for line in file:lines() do
    local actor,target,stance,action
    if version == "R2AI2" then
        actor,target,stance,action = line:match("^([%w_]+)\t([%w_]+)\t(-?%d+)\t([%w_]+)$")
    else
        actor,target,stance = line:match("^([%w_]+)\t([%w_]+)\t(-?%d+)$")
        action = "stance"
    end
    local order = {actor=actor,target=target,stance=tonumber(stance),action=action}
    if action == "global_trade" or action == "global_trade_border" then
        global_orders[#global_orders+1] = order
    else
        requested[#requested+1] = order
    end
end
file:close()
assert(header == version .. "\t" .. turn .. "\t" .. ticket.token, "Stale or unrelated orders")
assert(#global_orders <= 20 and (#global_orders == 0 or ticket.global_trade), "Global trade not enabled or budget exceeded")
local function factions_now(current_model)
    local active = {}
    local factions = current_model:world():faction_list()
    for i=0,factions:num_items()-1 do
        local f = factions:item_at(i)
        if f:name() ~= "rebels" and f:region_list():num_items() > 0 then active[f:name()] = f end
    end
    return active
end
local function treaties(faction, target)
    local ok, details = pcall(function() return faction:treaty_details() end)
    if not ok or type(details) ~= "table" or type(details[target]) ~= "table" then return nil end
    local result = {}
    for index,name in pairs(details[target]) do
        if type(index) == "number" and type(name) == "string" then result[name] = true end
    end
    return result
end
local function base_action(action)
    if action == "propose_trade_auto" or action == "propose_trade_auto_border" then return "propose_trade" end
    return action
end
local function is_auto_trade(action)
    return action == "propose_trade_auto" or action == "propose_trade_auto_border"
end
local function eligible(action, faction, target)
    action = base_action(action)
    if action == "stance" then return true end
    local t = treaties(faction, target)
    if not t then return false end
    local war = t.current_treaty_at_war
    local allied = t.current_treaty_defensive_alliance or t.current_treaty_military_alliance
    if action == "propose_peace" then return war == true end
    if action == "propose_trade" then
        return not war and not t.current_treaty_trade_agreement and
            not t.current_treaty_trade_embargoed and not t.current_treaty_embargoing_trade
    end
    if action == "seek_alliance" then return not war and not allied end
    if action == "declare_war" then return not war and not allied end
    return false
end
local function routes_available(a, b)
    local ok, available = pcall(function()
        return a:unused_international_trade_route() == true and b:unused_international_trade_route() == true
    end)
    return ok and available
end
local function shares_border(a, b)
    local ok, result = pcall(function()
        local owned = {}
        local regions = b:region_list()
        for i=0,regions:num_items()-1 do owned[regions:item_at(i):name()] = true end
        regions = a:region_list()
        for i=0,regions:num_items()-1 do
            local adjacent = regions:item_at(i):adjacent_region_list()
            for j=0,adjacent:num_items()-1 do
                if owned[adjacent:item_at(j):name()] then return true end
            end
        end
        return false
    end)
    return ok and result
end
local active, used = factions_now(model), {}
-- Bound by the actual game roster, not a fixed faction-count limit.
local active_ai_count = 0
for _,f in pairs(active) do
    if not f:is_human() then active_ai_count = active_ai_count + 1 end
end
assert(#requested <= active_ai_count, "More orders than active AI factions")
for _,order in ipairs(requested) do
    local a,b,s,action = order.actor,order.target,order.stance,order.action
    assert(a and b and a ~= b and active[a] and active[b], "Invalid faction")
    assert(not active[a]:is_human() and not used[a], "Human actor or duplicate")
    assert(s == -2 or s == -1 or s == 1 or s == 2, "Invalid stance")
    assert(active[a]:faction_attitudes()[b] ~= nil, "Target not known to actor")
    assert(action == "stance" or
        (s > 0 and (action == "propose_peace" or base_action(action) == "propose_trade" or action == "seek_alliance")) or
        (s < 0 and action == "declare_war"), "Invalid action/stance")
    assert(not is_auto_trade(action) or not active[b]:is_human(), "Automatic trade cannot target human faction")
    assert(eligible(action, active[a], b), "Treaty status changed or unavailable")
    used[a] = order
end
local global_used, trade_parties = {}, {}
for _,order in ipairs(requested) do
    if base_action(order.action) == "propose_trade" then
        trade_parties[order.actor], trade_parties[order.target] = true, true
    end
end
for _,order in ipairs(global_orders) do
    local a,b = order.actor,order.target
    assert(a and b and a ~= b and order.stance == 1, "Invalid global trade order")
    assert(not global_used[a] and not global_used[b], "Duplicate global trade party")
    assert(not trade_parties[a] and not trade_parties[b], "Conflicting trade order")
    assert(not (used[a] and used[a].target == b) and not (used[b] and used[b].target == a), "Conflicting managed diplomacy")
    assert(not (active[a] and active[a]:is_human()) and not (active[b] and active[b]:is_human()), "Global trade cannot target human")
    global_used[a], global_used[b] = true,true
end
local function execute_agreement(current_game, action, actor, target)
    if action == "propose_peace" then
        current_game:force_make_peace(actor,target)
    elseif action == "propose_trade" then
        current_game:force_make_trade_agreement(actor,target)
    else
        error("Unsupported agreement")
    end
    execution_log("Engine command returned: " .. action .. " " .. actor .. " -> " .. target)
    consul.console.write("R2AI accepted agreement queued: " .. actor .. " -> " .. target .. " (" .. action .. "); read back next turn.")
end

-- Expose explicit player choice, valid only until this export/turn ends.
-- Never accept an offer on the human player's behalf.
r2ai_offers = {}
r2ai_accept_offer = function(actor)
    assert(r2ai_live_enabled and r2ai_live_human, "Offers only during the live human turn")
    local offer = r2ai_offers and r2ai_offers[actor]
    assert(offer and r2ai_pending == ticket, "No current offer from this faction")
    local current_game = consul._game()
    local current_model = current_game:model()
    assert(current_model:turn_number() == ticket.turn, "Offer expired")
    local factions = factions_now(current_model)
    assert(factions[offer.actor] and factions[offer.target] and
        not factions[offer.actor]:is_human() and factions[offer.target]:is_human(),
        "Offer parties no longer eligible")
    assert(eligible(offer.action, factions[offer.actor], offer.target) and
           eligible(offer.action, factions[offer.target], offer.actor), "Treaty status changed or unavailable")
    if offer.action == "propose_trade" then
        assert(routes_available(factions[offer.actor], factions[offer.target]), "No confirmed available trade route")
    end
    r2ai_offers[actor] = nil
    execute_agreement(current_game, offer.action, offer.actor, offer.target)
end
r2ai_decline_offer = function(actor)
    assert(r2ai_pending == ticket and r2ai_offers and r2ai_offers[actor], "No current offer")
    r2ai_offers[actor] = nil
    consul.console.write("R2AI offer declined: " .. actor)
end
r2ai_list_offers = function()
    if not r2ai_offers or next(r2ai_offers) == nil then consul.console.write("R2AI: no current pending offers.") end
    for a,o in pairs(r2ai_offers or {}) do
        consul.console.write("R2AI OFFER: " .. a .. " -> " .. o.target .. " (" .. o.action .. ")")
    end
end

-- Mark consumed before any engine calls; do not retry partial application.
ticket.consumed = true
local completed_trade_pairs = {}
local function execute_ai_trade(a,b,require_border)
    -- Recheck both factions immediately before asking the engine to change the treaty.
    if active[a]:is_human() or active[b]:is_human() or
        not eligible("propose_trade", active[a], b) or not eligible("propose_trade", active[b], a) or
        not routes_available(active[a],active[b]) or (require_border and not shares_border(active[a],active[b])) then
        execution_log("Trade skipped: live route/treaty/border check failed for " .. a .. " -> " .. b)
        consul.console.write("R2AI trade not eligible; retaining stance only: " .. a .. " -> " .. b)
        return
    end
    local pair = a < b and (a .. ":" .. b) or (b .. ":" .. a)
    if completed_trade_pairs[pair] then return end
    completed_trade_pairs[pair] = true
    execute_agreement(game, "propose_trade", a,b)
end
for _,order in ipairs(requested) do
    local a,b,s,action = order.actor,order.target,order.stance,order.action
    execution_log("Managed action: " .. action .. " " .. a .. " -> " .. b)
    game:cai_strategic_stance_manager_promote_specified_stance_towards_target_faction_by_number(a,b,s)
    consul.console.write("R2AI requested stance " .. s .. ": " .. a .. " -> " .. b)
    local read_ok, readback = pcall(function()
        return model:campaign_ai():strategic_stance_between_factions_promotion_is_active(a,b,s)
    end)
    if read_ok then consul.console.write("R2AI stance promotion active: " .. tostring(readback)) end
    if is_auto_trade(action) then
        consul.console.write("R2AI cooperative AI trade policy: " .. a .. " -> " .. b)
        execute_ai_trade(a,b,action == "propose_trade_auto_border")
    elseif action == "propose_peace" or action == "propose_trade" then
        if active[b]:is_human() then
            r2ai_offers[a] = order
            consul.console.write("R2AI OFFER: " .. a .. " -> " .. b .. " (" .. action .. "). Accept: r2ai_accept_offer('" .. a .. "')")
        else
            local reverse = used[b]
            if reverse and reverse.target == a and reverse.action == action then
                if a < b then
                    if action == "propose_trade" then execute_ai_trade(a,b,false)
                    else execute_agreement(game, action, a, b) end
                end
            else
                consul.console.write("R2AI unilateral AI offer; native diplomacy continues: " .. a .. " -> " .. b)
            end
        end
    elseif action == "seek_alliance" then
        consul.console.write("R2AI alliance intention; native AI retains treaty control: " .. a .. " -> " .. b)
    elseif action == "declare_war" then
        game:force_declare_war(a,b)
        execution_log("Engine command returned: declare_war " .. a .. " -> " .. b)
        consul.console.write("R2AI war declaration queued: " .. a .. " -> " .. b)
    end
end
for _,order in ipairs(global_orders) do
    local a,b = order.actor,order.target
    if active[a] and active[b] then
        consul.console.write("R2AI global trade policy: " .. a .. " -> " .. b)
        -- Global trade is economic only; do not change either geopolitical stance.
        execute_ai_trade(a,b,order.action == "global_trade_border")
    end
end
consul.console.write("R2AI processed " .. #requested .. " managed requests and " .. #global_orders .. " global trade pairs; game outcomes are not guaranteed.")
return #requested .. " managed requests, " .. #global_orders .. " global trade pairs; treaty outcomes pending"
end

receipt("started", "Lua received batch; validating")
local ok, result = pcall(apply_batch)
if ok then
    receipt("processed", result)
else
    receipt("failed", result)
    -- Never automatically replay a possibly partially applied batch.
    ticket.consumed = true
    error(result)
end
