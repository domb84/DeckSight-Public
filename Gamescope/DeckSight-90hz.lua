-- colorimetry spec
local decksight_oled_colorimetry_spec = {
    r = { x = 0.6816, y = 0.3154 },
    g = { x = 0.2402, y = 0.7158 },
    b = { x = 0.1376, y = 0.0458 },
    w = { x = 0.3095, y = 0.3164 }
}

-- colorimetry measured
local decksight_oled_colorimetry_measured = {
    r = { x = 0.6854, y = 0.3158 },
    g = { x = 0.2451, y = 0.7140 },
    b = { x = 0.1376, y = 0.0526 },
    w = { x = 0.3117, y = 0.3197 }
}

-- Static Dynamic Refresh Range (40-90Hz).
-- 81-89 Hz need bridge Fix v3 or later (eDP 2 x 5.4 Gbps) and the extra pixel clock below.
-- 90 Hz also needs the E31 bridge firmware (or later), which sets the panel's oscillator trim
-- (group F CE 06) on every wake. Without it, touch at 90 Hz is about 20x noisier: the
-- touchscreen picks up the panel's own noise in a band around 89.6-91 Hz. With CE 06 the
-- measured 90 Hz noise is close to 89 Hz's (firmware/TOUCH-TIMING-RESULTS.md, "Round 4" on).
-- With older bridge firmware use DeckSight-85hz.lua.
-- Omitted RRs with less stable inits
local deckSight_refresh_rates = {
    40, 41, 42, 43, 44, 45, 46, 47, 48, 49,
    50, 51, 52, 53, 54, 55, 56, 57, 58, 59,
    60, 61, 62, 63, 64, 65, 66, 67, 68, 69,
    70, 71, 72, 73, 74, 75, 76, 77, 78, 79,
    80, 81, 82, 83, 84, 85, 86, 87, 88, 89,
    90
}

-- Timings above 80 Hz: { h front porch, h sync, h back porch, v front porch, v sync, v back porch }.
-- Each one tested touch-clean and with a normal picture (firmware/TOUCH-TIMING-RESULTS.md,
-- "Other refresh rates" and "Blanking with the oscillator trim"). 81-86 Hz only shrink the
-- horizontal back porch; 87-89 Hz also shrink the vertical back porch (never below 18: 0 and 1
-- went black); 90 Hz also cuts the h sync to 19, keeping 89 Hz's pixel clock (201.8 MHz).
-- Fewer than 1955 lines per frame goes black, and more lines at 90 Hz bring the touch noise
-- back, so don't change the 90 Hz vertical timing.
local deckSight_timings = {
    [81] = { 48, 32, 73, 3, 14, 61 },
    [82] = { 48, 32, 58, 3, 14, 61 },
    [83] = { 48, 32, 43, 3, 14, 61 },
    [84] = { 48, 32, 29, 3, 14, 61 },
    [85] = { 48, 32, 15, 3, 14, 61 },
    [86] = { 48, 32, 1, 3, 14, 61 },
    [87] = { 48, 32, 0, 3, 14, 40 },
    [88] = { 48, 32, 0, 3, 14, 18 },
    [89] = { 48, 32, 0, 3, 14, 18 },
    [90] = { 48, 19, 0, 3, 14, 18 },
}

local deckSight_modegen = function(base_mode, refresh)
    local mode = base_mode

    -- Set fixed resolution for DeckSight OLED (rotated)
    gamescope.modegen.set_resolution(mode, 1080, 1920)

    -- Set porch timings based on actual EDID values (mode, FP, Sync, BP)
    -- vsync increase seems to improve init sync
    local t = deckSight_timings[refresh]
    if t then
        gamescope.modegen.set_h_timings(mode, t[1], t[2], t[3])
        gamescope.modegen.set_v_timings(mode, t[4], t[5], t[6])
    else
        gamescope.modegen.set_h_timings(mode, 48, 32, 80)
        gamescope.modegen.set_v_timings(mode, 3, 14, 61)
    end

    -- Recalculate pixel clock and vrefresh based on new timing and refresh
    mode.clock = gamescope.modegen.calc_max_clock(mode, refresh)
    mode.vrefresh = gamescope.modegen.calc_vrefresh(mode)

    return mode
end

-- DeckSight OLED Registration
gamescope.config.known_displays.decksight = {
    pretty_name = "DeckSight OLED",
    dynamic_refresh_rates = deckSight_refresh_rates,
    dynamic_modegen = deckSight_modegen,

    colorimetry = decksight_oled_colorimetry_measured, --select measured or spec

    hdr = {
        supported = true,
        force_enabled = true,
        eotf = gamescope.eotf.gamma22,
        max_content_light_level = 800,
        max_frame_average_luminance = 700,
        min_content_light_level = 0
    },

    matches = function(display)
    if display.vendor == "DSO" and display.product == 0x5001 then
        debug("[DeckSight] matched DSO:5001")
        return 5000
        end
        return -1
        end
}

debug("Registered DeckSight OLED, don't hurt yourself")


