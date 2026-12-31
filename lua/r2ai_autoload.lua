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
    if type(events) == "table" and type(events.FirstTickAfterWorldCreated) == "table" then
        if not r2ai_autoload_registered then
            r2ai_autoload_registered = true
            table.insert(events.FirstTickAfterWorldCreated, function()
                if r2ai_live_enabled then return end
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
