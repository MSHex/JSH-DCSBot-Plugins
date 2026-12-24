-- JSH Ranks: rank gates for the dynamic campaign's F10 Support Store.
--
-- The Token Economy script (TOKEN_STORE) sells support from an F10 menu with
-- no rank check. This wraps TOKEN_STORE.PurchaseSupport, the one function
-- every menu button calls, and refuses an item whose required rank the pilot
-- has not reached. The token script itself is not modified.
--
-- The bot pushes, with jsh_ranks_support.set():
--   pos   player name -> position on the rank ladder (1 = lowest)
--   req   store item name -> {pos = n, rank = "Second Lieutenant (O-1)"}
-- Both are positions on the same ladder, so the check is a plain compare.

jsh_ranks_support = jsh_ranks_support or {}
local JS = jsh_ranks_support

JS.pos = JS.pos or {}
JS.req = JS.req or {}
JS.label = true

local function log(msg) env.info("[jsh_ranks] support store: " .. msg) end

-- Merges like jsh_ranks.set: a push only carries the pilots on the server now.
function JS.set(pos, req, label)
  for name, p in pairs(pos or {}) do JS.pos[name] = p end
  JS.req = req or {}
  JS.label = label ~= false
  JS.attach()
end

local function baseName(item)
  return item._jsrName or item.name
end

-- Show the required rank code in the button: "Request Artillery (O-1) [5 Tokens]".
-- The original name is kept on the item, so this is done once and undone if
-- the requirement goes away.
-- Returns true if any button text changed.
function JS.labelItems()
  if type(TOKEN_STORE) ~= "table" or type(TOKEN_STORE.SupportStore) ~= "table" then return false end
  local changed = false
  for _, item in ipairs(TOKEN_STORE.SupportStore) do
    if type(item) == "table" and item.name then
      item._jsrName = baseName(item)
      local r = JS.req[item._jsrName]
      local code = r and r.rank and r.rank:match("%(([^%)]+)%)")
      local want = (JS.label and code) and (item._jsrName .. " (" .. code .. ")") or item._jsrName
      if item.name ~= want then item.name = want; changed = true end
    end
  end
  return changed
end

-- Re-checked on every set(): the token script may load after this one, and a
-- latch would leave the store ungated without a word in dcs.log.
function JS.attach()
  if type(TOKEN_STORE) ~= "table" or type(TOKEN_STORE.PurchaseSupport) ~= "function" then
    if not JS.warned then
      JS.warned = true
      log("TOKEN_STORE not loaded yet - will retry on the next push")
    end
    return
  end
  local relabelled = JS.labelItems()
  if TOKEN_STORE.PurchaseSupport == JS.wrapped then
    -- Rebuild menus only when a label changed: a rebuild closes an F10 menu
    -- a pilot has open, and pushes come on every connect and slot change.
    if relabelled and TOKEN_STORE.RefreshAllMenus then pcall(TOKEN_STORE.RefreshAllMenus) end
    return
  end
  if JS.wrapped then log("PurchaseSupport was replaced - re-attaching") end

  local original = TOKEN_STORE.PurchaseSupport
  local wrapper = function(args)
    local item = args and args.item
    local r = item and JS.req[baseName(item)]
    if r then
      local unit = args.clientName and Unit.getByName(args.clientName)
      local player
      if unit and unit:isExist() then
        local ok, got = pcall(function() return unit:getPlayerName() end)
        if ok then player = got end
      end
      local have = player and JS.pos[player]
      if not have or have < r.pos then
        local why = have and "" or "\n(Your rank has not reached the mission yet - try again in a minute.)"
        if unit and unit:isExist() then
          trigger.action.outTextForUnit(unit:getID(), string.format(
            "%s requires %s or higher.%s", baseName(item), r.rank, why), 15)
        end
        log("refused " .. baseName(item) .. " to " .. tostring(player) .. " (position "
            .. tostring(have) .. ", needs " .. r.pos .. ")")
        return
      end
    end
    return original(args)
  end
  TOKEN_STORE.PurchaseSupport = wrapper
  JS.wrapped = wrapper
  JS.original = original
  -- Built menus hold the function they were built with: rebuild them so
  -- every button goes through the gate.
  if TOKEN_STORE.RefreshAllMenus then pcall(TOKEN_STORE.RefreshAllMenus) end
  log("attached to TOKEN_STORE")
end

pcall(JS.attach)
log("loaded")
