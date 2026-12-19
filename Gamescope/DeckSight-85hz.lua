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

-- Static Dynamic Refresh Range (40-85Hz). 81-85 Hz need bridge Fix v3 (0xEB, eDP 2 x 5.4 Gbps)
-- and the extra pixel clock below. With other bridge firmware use DeckSight.lua (40-80 Hz).
-- Omitted RRs with less stable inits
--
-- Capped at 85, not 90: the touchscreen gets bad (a held finger jumps about, or is reported as
-- repeated press/release) from about 89.6 Hz up. The cause (found 2026-12-17) is the panel's LINE
-- rate, refresh x lines per frame: near 176 kHz the panel's line switching lands in the touch
-- controller's drive band (FT3519T: 50-400 kHz). 85 Hz and 80 Hz both went bad when given enough
-- lines to reach 176 kHz, and 90 Hz can't get below it (fewer than ~1955 lines is black). So keep
-- the line rate well under ~174 kHz: at 85 Hz that means no more than ~2040 lines (this script
-- uses 1956 = 166 kHz). Full test log: firmware/TOUCH-TIMING-RESULTS.md. Don't raise this above
-- 85 without re-reading that file.
local deckSight_refresh_rates = {
    40, 41, 42, 43, 44, 45, 46, 47, 48, 49,
    50, 51, 52, 53, 54, 55, 56, 57, 58, 59,
    60, 61, 62, 63, 64, 65, 66, 67, 68, 69,
    70, 71, 72, 73, 74, 75, 76, 77, 78, 79,
    80, 81, 82, 83, 84, 85
}

-- Horizontal back porch for each 81-85 Hz rate (front porch/sync, and all vertical timing,
-- stay exactly as they are at 80 Hz - see firmware/TOUCH-TIMING-RESULTS.md's "Other refresh
-- rates" table, where each of these was individually confirmed clean).
local deckSight_h_back_porch = { [81] = 73, [82] = 58, [83] = 43, [84] = 29, [85] = 15 }

local deckSight_modegen = function(base_mode, refresh)
    local mode = base_mode

    -- Set fixed resolution for DeckSight OLED (rotated)
    gamescope.modegen.set_resolution(mode, 1080, 1920)

    -- Set porch timings based on actual EDID values (mode, FP, Sync, BP)
    -- vsync increase seems to improve init sync
    -- Only 81-85 Hz need the bridge's faster eDP link and the extra pixel
    -- clock that comes with it. Front porch, sync and all vertical timing
    -- stay exactly as they are at 80 Hz; only the horizontal back porch
    -- shrinks, by the lookup table above - this is the recipe that tested
    -- clean, by direct measurement, for every one of 81-85 Hz (see
    -- firmware/TOUCH-TIMING-RESULTS.md). An earlier version of this file
    -- guessed that the touchscreen issue above 80 Hz was about which axis
    -- blanking came from; that was wrong - it's the line rate (see the
    -- cap-at-85 note above), so adding vertical lines makes touch worse.
    --
    -- Vertical: 1956 lines in all (1920 + 3 + 14 + 19), the EDID's own frame length (r04's EDID uses
    -- 8, 2, 26). The panel's low-brightness PWM pattern is built for a 1956-line frame: the old
    -- 3, 14, 61 (1998 lines) left ~10 bands across a white screen below about 40% brightness
    -- (tested 2026-12-16: gone with 3, 14, 19 and with 8, 2, 26). Front porch and the 14-line
    -- sync are kept; only the back porch is shorter. The pixel clock drops ~2% at every rate.
    if refresh > 80 then
        gamescope.modegen.set_h_timings(mode, 48, 32, deckSight_h_back_porch[refresh])
        gamescope.modegen.set_v_timings(mode, 3, 14, 19)
    else
        gamescope.modegen.set_h_timings(mode, 48, 32, 80)
        gamescope.modegen.set_v_timings(mode, 3, 14, 19)
    end

    -- Recalculate pixel clock and vrefresh based on new timing and refresh.
    -- The clock is rounded UP to 10 kHz (calc_max_clock rounds up to 1 kHz), the EDID's step:
    -- the bridge's own EDID (E37 and later) lists these same modes with these same clocks, so
    -- KDE and Game Mode run identical modes. Up, so calc_vrefresh's floor still gives `refresh`.
    mode.clock = math.floor( ( ( mode.htotal * mode.vtotal * refresh ) + 9999 ) / 10000 ) * 10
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


