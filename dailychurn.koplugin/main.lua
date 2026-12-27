local DataStorage = require("datastorage")
local Device = require("device")
local InputDialog = require("ui/widget/inputdialog")
local InfoMessage = require("ui/widget/infomessage")
local NetworkMgr = require("ui/network/manager")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local http = require("socket.http")
local lfs = require("libs/libkoreader-lfs")
local logger = require("logger")
local ltn12 = require("ltn12")
local socket = require("socket")
local socketutil = require("socketutil")

local HOUR = 8 -- when the Kobo wakes itself to fetch
local dir = DataStorage:getDataDir() .. "/dailychurn"

local function todayPath()
    return dir .. "/churn-" .. os.date("%Y-%m-%d") .. ".pdf"
end

-- "host:port/token", several separated by spaces (e.g. home address, then Tailscale)
local function servers()
    local list = {}
    for address in (G_reader_settings:readSetting("dailychurn_server") or ""):gmatch("%S+") do
        local host = address:gsub("^https?://", ""):gsub("/+$", "")
        table.insert(list, "http://" .. host .. "/")
    end
    return list
end

local function fetch()
    local path = todayPath()
    if lfs.attributes(path, "mode") then return true end
    lfs.mkdir(dir)
    local part = dir .. "/download.part"
    for _, base in ipairs(servers()) do
        -- short timeouts: after an alarm wake there are only 30 seconds
        socketutil:set_timeout(4, 15)
        local ok, code = pcall(function()
            return socket.skip(1, http.request{
                url = base .. path:match("[^/]+$"),
                sink = ltn12.sink.file(assert(io.open(part, "wb"))),
            })
        end)
        socketutil:reset_timeout()
        local f = io.open(part, "rb")
        local head = f and f:read(5)
        if f then f:close() end
        if ok and code == 200 and head == "%PDF-" then
            os.rename(part, path)
            -- keep a week
            local old = {}
            for name in lfs.dir(dir) do
                if name:match("^churn%-.*%.pdf$") then table.insert(old, name) end
            end
            table.sort(old)
            for i = 1, #old - 7 do os.remove(dir .. "/" .. old[i]) end
            return true
        end
        logger.warn("dailychurn: fetch failed", code)
        os.remove(part)
    end
    return false
end

local function open()
    G_reader_settings:saveSetting("dailychurn_opened", os.date("%Y-%m-%d"))
    require("apps/reader/readerui"):showReader(todayPath())
end

-- opens the paper the first time it is available each day
local function fetchAndOpenOnce()
    if G_reader_settings:readSetting("dailychurn_opened") == os.date("%Y-%m-%d") then return end
    if lfs.attributes(todayPath(), "mode") or (NetworkMgr:isConnected() and fetch()) then open() end
end

local alarm
local function schedule()
    if not Device.wakeup_mgr then return end
    Device.wakeup_mgr:removeTasks(nil, alarm)
    local t = os.date("*t")
    t.hour, t.min, t.sec = HOUR, 0, 0
    if os.time(t) <= os.time() + 60 then t.day = t.day + 1 end
    Device.wakeup_mgr:addTask(os.time(t) - os.time(), alarm)
end

alarm = function()
    -- needs Network > "Action when Wi-Fi is off" set to "turn on"
    NetworkMgr:goOnlineToRun(fetch)
    -- tomorrow; the running task is removed by KOReader after this returns
    local t = os.date("*t")
    t.day, t.hour, t.min, t.sec = t.day + 1, HOUR, 0, 0
    Device.wakeup_mgr:addTask(os.time(t) - os.time(), alarm)
end

local DailyChurn = WidgetContainer:extend{ name = "dailychurn" }

function DailyChurn:init()
    self.ui.menu:registerToMainMenu(self)
end

local function editServer()
    local dialog
    dialog = InputDialog:new{
        title = "Daily Churn server",
        input = G_reader_settings:readSetting("dailychurn_server") or "",
        input_hint = "192.168.1.10:8098/token",
        buttons = {{
            { text = "Cancel", id = "close", callback = function() UIManager:close(dialog) end },
            { text = "Save", is_enter_default = true, callback = function()
                G_reader_settings:saveSetting("dailychurn_server", dialog:getInputText())
                UIManager:close(dialog)
            end },
        }},
    }
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

local function getNow()
    if #servers() == 0 then return editServer() end
    NetworkMgr:runWhenOnline(function()
        if fetch() then
            open()
        else
            UIManager:show(InfoMessage:new{ text = "Today's paper isn't available from the server." })
        end
    end)
end

function DailyChurn:addToMainMenu(menu_items)
    menu_items.dailychurn = {
        text = "Daily Churn",
        sorting_hint = "tools",
        sub_item_table = {
            { text = "Get today's paper", callback = getNow },
            { text = "Server address", keep_menu_open = true, callback = editServer },
        },
    }
end

function DailyChurn:onSuspend() schedule() end

function DailyChurn:onResume()
    UIManager:scheduleIn(2, fetchAndOpenOnce)
end

function DailyChurn:onNetworkConnected()
    UIManager:scheduleIn(2, fetchAndOpenOnce)
end

return DailyChurn
