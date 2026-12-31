-- Loaded from the campaign startup script, not from a Scriptum button.
-- Never issue campaign commands while the save is being deserialized.
do
    local root = __BRIDGE_PATH__
    local function report(message)
        local file = io.open(root .. "/lifecycle.log", "a")
        if file then
            file:write(tostring(os.time()), " ", message, "\n")
            file:close()
        end
        pcall(function() consul.console.write("R2AI: " .. message) end)
    end
    local function valid_id(value)
        return type(value) == "string" and value:match("^%d+%-%x+%-%d+$")
    end
    local function ensure_id()
        if not valid_id(r2ai_campaign_id) then
            -- A new identity is persisted in the next game save. Do not use
            -- the engine RNG (it may influence vanilla simulation).
            local address = tostring({}):match("0x(%x+)") or "0"
            r2ai_campaign_id = tostring(os.time()) .. "-" .. address:lower()
                .. "-" .. tostring(math.floor(os.clock() * 1000000))
        end
        return r2ai_campaign_id
    end
    if type(events) == "table" and type(events.FirstTickAfterWorldCreated) == "table"
        and type(events.SavingGame) == "table" and type(events.LoadingGame) == "table" then
        if not r2ai_autoload_registered then
            r2ai_autoload_registered = true
            table.insert(events.LoadingGame, function(context)
                r2ai_campaign_id = nil
                r2ai_campaign_identity_failed = nil
                local ok, value = pcall(function()
                    return consul._game():load_named_value("r2ai_campaign_identity_v1", "", context)
                end)
                if ok and valid_id(value) then
                    r2ai_campaign_id = value
                elseif not ok or (value ~= nil and value ~= false and value ~= "") then
                    report("Campaign identity unavailable or invalid: " .. tostring(value))
                    r2ai_campaign_identity_failed = true
                end
            end)
            table.insert(events.SavingGame, function(context)
                if r2ai_campaign_identity_failed then return end
                local ok, err = pcall(function()
                    consul._game():save_named_value("r2ai_campaign_identity_v1", ensure_id(), context)
                end)
                if not ok then report("Campaign identity save failed: " .. tostring(err)) end
            end)
            table.insert(events.FirstTickAfterWorldCreated, function()
                if r2ai_live_enabled then return end
                if r2ai_campaign_identity_failed then
                    report("Autoload suspended: campaign identity unavailable.")
                    return
                end
                report("Campaign identity: " .. ensure_id())
                r2ai_autoload_boot = true
                local ok, err = pcall(dofile, root .. "/r2ai_live.lua")
                r2ai_autoload_boot = nil
                if ok then
                    report("Campaign reloaded; live bridge registered for next human turn.")
                else
                    report("Autoload failed: " .. tostring(err))
                end
            end)
            report("Campaign startup hook registered.")
        end
    else
        report("Autoload unavailable: FirstTickAfterWorldCreated event missing.")
    end
end
