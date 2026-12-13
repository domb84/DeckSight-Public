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
-- Capped at 85, not 90: the touchscreen gets bad (FocalTech tracking-ID churn - a held finger
-- gets reported as repeated press/release) in a refresh-rate band that starts around 89.6 Hz and
-- is confirmed bad through at least 91 Hz. This isn't about blanking time or pixel clock - both
-- were isolated and ruled out (clean at 85 Hz with 90 Hz's blanking and clock, independently) -
-- it's the refresh rate VALUE itself, almost certainly a beat/resonance between the display's
-- refresh and the touch IC's own fixed internal scan rate (see US8836666B2 for the general
-- mechanism). The fix is on the touch controller's side, which this project doesn't control.
-- Full test log, table and research notes: firmware/TOUCH-TIMING-RESULTS.md.
-- 89 Hz tested clean, but 85 Hz is the one that was also used as the isolation baseline in that
-- investigation (tested clean under both tight and loose blanking/clock), so it has the most
-- margin from the confirmed-bad band. Don't raise this above 85 without re-reading that file.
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
    -- blanking came from; later, better-isolated testing showed that's
    -- wrong - it's the refresh rate value itself, not blanking placement
    -- (see the cap-at-85 note above) - so don't reintroduce that theory.
    if refresh > 80 then
        gamescope.modegen.set_h_timings(mode, 48, 32, deckSight_h_back_porch[refresh])
        gamescope.modegen.set_v_timings(mode, 3, 14, 61)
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


