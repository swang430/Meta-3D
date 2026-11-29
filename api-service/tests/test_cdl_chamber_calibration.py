from app.services.road_test.cdl_chamber import coverage


def test_full_occupied_band_and_test_zone_are_checked():
    calibration = dict(mock_only=True, frequency_min_mhz=3490, frequency_max_mhz=3510,
                       bandwidth_mhz=100, quiet_zone_diameter_m=1, valid_until="2099-01-01T00:00:00Z")
    issues = " ".join(coverage(calibration, 3500, 40, 2))
    assert "3480–3490 MHz" in issues and "3510–3520 MHz" in issues
    assert "2 m" in issues
    assert coverage(calibration, 3500, 20, 1) == []


def test_reuse_is_scoped_to_wiring_and_a_single_valid_record():
    from types import SimpleNamespace
    from app.services.road_test.cdl_chamber import choose_calibration
    chamber = SimpleNamespace(id="A", quiet_zone_diameter_m=1)
    mapping = [dict(probe_id="probe", output_port=1, polarization="V", position=dict(azimuth=0,elevation=0,radius=1))]
    calibration = dict(mock_only=True, frequency_min_mhz=3400, frequency_max_mhz=3600,
                       bandwidth_mhz=50, quiet_zone_diameter_m=1, valid_until="2099-01-01T00:00:00Z")
    record = dict(kind="ota_manifest", chamber_id="A", direction="downlink", scenario_id="上次场景",
                  probe_mapping=mapping, calibration=calibration)
    def check(entries, selected=None, rows=mapping):
        return choose_calibration(entries, chamber, "downlink", rows, 3500, 40, selected)
    old, _, error = check([record, dict(record,scenario_id="另一场景")])
    assert not error and old["calibration"] == calibration
    other = dict(record, calibration=dict(calibration,bandwidth_mhz=60))
    ambiguous, options, issue = check([record,other])
    assert ambiguous is None and len(options)==2 and "多条" in issue
    assert check([other,record],old["id"])[0] == old
    assert check([other],old["id"])[0] is None
    rewired = [dict(mapping[0],output_port=2)]
    assert "接线" in check([record],old["id"],rewired)[2]
    assert check([dict(record,chamber_id="B"),dict(record,direction="uplink")])[1] == []
    assert check([dict(record,calibration=dict(calibration,mock_only=False))])[0] is None


def test_damaged_old_probe_does_not_hide_valid_calibration():
    from types import SimpleNamespace
    from app.services.road_test.cdl_chamber import choose_calibration
    chamber = SimpleNamespace(id="A", quiet_zone_diameter_m=1)
    mapping = [dict(probe_id="p",output_port=1,polarization="H",position=dict(azimuth=0,elevation=0,radius=1))]
    damaged = [dict(mapping[0],position=dict(azimuth=10**800,elevation=0,radius=1))]
    cal = dict(mock_only=True,frequency_min_mhz=3400,frequency_max_mhz=3600,bandwidth_mhz=50,
               quiet_zone_diameter_m=1, valid_until="2099-01-01T00:00:00Z")
    valid = dict(kind="ota_manifest",chamber_id="A",direction="downlink",calibration=cal,probe_mapping=mapping)
    chosen, options, issue = choose_calibration([dict(valid,probe_mapping=damaged),valid],chamber,"downlink",
                                               mapping,3500,40,None)
    assert not issue and chosen["calibration"] == cal and len(options) == 2
    assert any("不完整" in " ".join(o["reasons"]) for o in options)
