from plugins.rankstatus.ranks import progress_bar, SPACER


def test_bar_fills_with_progress():
    assert progress_bar(0, 24000) == '▱▱▱▱▱▱▱▱▱▱ 0%'
    assert progress_bar(16248, 24000) == '▰▰▰▰▰▰▱▱▱▱ 67%'      # Ajax: Major, 16,248 / 24,000
    assert progress_bar(402.2, 768) == '▰▰▰▰▰▱▱▱▱▱ 52%'       # 402h 12m / 768h


def test_full_only_when_met():
    assert progress_bar(23990, 24000) == '▰▰▰▰▰▰▰▰▰▱ 99%'
    assert progress_bar(24000, 24000) == '▰▰▰▰▰▰▰▰▰▰ 100%'
    assert progress_bar(30000, 24000) == '▰▰▰▰▰▰▰▰▰▰ 100%'    # never overflows


def test_odd_inputs():
    assert progress_bar(-5, 100).startswith('▱' * 10)
    assert progress_bar(5, 0) == '▰' * 10 + ' 100%'


def test_spacer_survives_discord_trimming():
    assert SPACER.endswith('​') and SPACER.startswith('\n')


def test_airframe_names():
    from plugins.rankstatus.ranks import airframe_name
    assert airframe_name('F-16C_50') == 'F-16C'
    assert airframe_name('FA-18C_hornet') == 'F/A-18C'
    assert airframe_name('C-130J-30') == 'C-130J'
    assert airframe_name('Some_Mod_Jet') == 'Some_Mod_Jet'      # unknown: as DCS names it


def test_bar_starts_at_the_current_rank():
    # Ranks at 1,000 and 2,000 credits: just promoted is 0%, halfway is 50%.
    assert progress_bar(1000, 2000, start=1000) == '▱▱▱▱▱▱▱▱▱▱ 0%'
    assert progress_bar(1500, 2000, start=1000) == '▰▰▰▰▰▱▱▱▱▱ 50%'
    assert progress_bar(2000, 2000, start=1000) == '▰▰▰▰▰▰▰▰▰▰ 100%'
    assert progress_bar(800, 2000, start=1000) == '▱▱▱▱▱▱▱▱▱▱ 0%'     # below the band (granted rank)
