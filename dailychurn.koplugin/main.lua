local DataStorage = require("datastorage")
local Device = require("device")
local DocSettings = require("docsettings")
local InputDialog = require("ui/widget/inputdialog")
local InfoMessage = require("ui/widget/infomessage")
local NetworkMgr = require("ui/network/manager")
local ReadHistory = require("readhistory")
local QRMessage = require("ui/widget/qrmessage")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local http = require("socket.http")
local lfs = require("libs/libkoreader-lfs")
local logger = require("logger")
local ltn12 = require("ltn12")
local socket = require("socket")
local socketutil = require("socketutil")

local HOUR = 6 -- when the Kobo wakes itself to fetch
local dir = DataStorage:getDataDir() .. "/dailychurn"

local function todayPath()
    return dir .. "/The Daily Churn " .. os.date("%Y-%m-%d") .. ".pdf"
end

-- removes earlier editions with their reading data and history entry
local function removeOld()
    if not lfs.attributes(todayPath(), "mode") then return end
    local ui = require("apps/reader/readerui").instance
    local reading = ui and ui.document and ui.document.file
    local old = {}
    for name in lfs.dir(dir) do
        local path = dir .. "/" .. name
        -- "churn-" is the name used before 1.2
        if (name:match("^The Daily Churn .*%.pdf$") or name:match("^churn%-.*%.pdf$"))
                and path ~= todayPath() and path ~= reading then
            table.insert(old, path)
        end
    end
    for _, path in ipairs(old) do
        os.remove(path)
        DocSettings.updateLocation(path) -- no new location: purges
        ReadHistory:fileDeleted(path)
    end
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

-- same as Export highlights > all books in history, without its pop-ups, and finished
-- before this returns: the alarm turns Wi-Fi off right afterwards
local function exportHighlights()
    local ui = require("apps/reader/readerui").instance or require("apps/filemanager/filemanager").instance
    local exporter = ui and ui.exporter
    if not exporter then return end
    if ui.document then ui:saveSettings() end
    local books = {}
    for _, book in pairs(exporter.parser:parseHistory()) do
        if #book > 0 then table.insert(books, book) end
    end
    if #books == 0 then return end
    for name, target in pairs(exporter.targets) do
        if target.is_remote and target:isEnabled() then
            target.timestamp = os.time()
            if not target:export(books) then logger.warn("dailychurn: highlight export failed", name) end
            target.timestamp = nil
        end
    end
end

local function fetch()
    local path = todayPath()
    if lfs.attributes(path, "mode") then return true end
    lfs.mkdir(dir)
    local part = dir .. "/download.part"
    for _, base in ipairs(servers()) do
        -- short timeouts: after an alarm wake there are only 30 seconds
        socketutil:set_timeout(5, 30)
        local ok, code = pcall(function()
            return socket.skip(1, http.request{
                url = base .. "churn-" .. os.date("%Y-%m-%d") .. ".pdf",
                sink = ltn12.sink.file(assert(io.open(part, "wb"))),
            })
        end)
        socketutil:reset_timeout()
        local f = io.open(part, "rb")
        local head = f and f:read(5)
        if f then f:close() end
        if ok and code == 200 and head == "%PDF-" then
            os.rename(part, path)
            -- whole page on screen, so one tap turns it
            local settings = DocSettings:open(path)
            settings:saveSetting("zoom_mode", "page")
            settings:saveSetting("kopt_page_scroll", 0)
            settings:flush()
            removeOld()
            -- KOReader internals: a change there must not cost the paper
            local exported, err = pcall(exportHighlights)
            if not exported then logger.warn("dailychurn: highlight export failed", err) end
            return true
        end
        logger.warn("dailychurn: fetch failed", code)
        os.remove(part)
    end
    return false
end

local function open()
    G_reader_settings:saveSetting("dailychurn_opened", os.date("%Y-%m-%d"))
    local ReaderUI = require("apps/reader/readerui")
    local current = ReaderUI.instance
    if current and current.document and current.document.file == todayPath() then return end
    ReaderUI:showReader(todayPath())
end

-- redraws the sleep screen with the front page, leaving the user's sleep screen setting alone
local function showFrontPage()
    if not Device.screen_saver_mode then return end
    local Screensaver = require("ui/screensaver")
    local saved = G_reader_settings:readSetting("screensaver_type")
    G_reader_settings:saveSetting("screensaver_type", "cover")
    Screensaver:close_widget()
    Screensaver:setup()
    Screensaver:show()
    G_reader_settings:saveSetting("screensaver_type", saved)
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
    local wifi_was_off = not NetworkMgr:isWifiOn()
    NetworkMgr:goOnlineToRun(fetch)
    -- a Kobo must not go back to sleep with Wi-Fi on
    if wifi_was_off then NetworkMgr:disableWifi() end
    if lfs.attributes(todayPath(), "mode") then
        -- both finish well inside the 30 seconds before it sleeps again
        UIManager:scheduleIn(1, open)
        UIManager:scheduleIn(10, showFrontPage)
    end
    -- tomorrow; the running task is removed by KOReader after this returns
    local t = os.date("*t")
    t.day, t.hour, t.min, t.sec = t.day + 1, HOUR, 0, 0
    Device.wakeup_mgr:addTask(os.time(t) - os.time(), alarm)
end

local DailyChurn = WidgetContainer:extend{ name = "dailychurn" }

function DailyChurn:init()
    self.ui.menu:registerToMainMenu(self)
    if self.ui.document and self.ui.document.file == todayPath() then
        UIManager:scheduleIn(1, removeOld)
    end
    -- in the paper, tapping a headline goes straight to a QR code for the phone
    local file = self.ui.document and self.ui.document.file
    if file and file:sub(1, #dir + 1) == dir .. "/" and self.ui.link then
        self.ui.link.onGoToExternalLink = function(_, url)
            UIManager:show(QRMessage:new{ text = url })
            return true
        end
    end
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
