from mlb_pipeline import bronze


def test_write_and_read_roundtrip(tmp_path):
    directory = tmp_path / "savant_gf" / "game_pk=123"
    payload = {"a": 1, "nested": [1, 2, 3]}

    path = bronze.write_json_gz(directory, payload)

    assert path.name == "data.json.gz"
    assert bronze.read_json_gz(path) == payload


def test_partition_dir():
    d = bronze.partition_dir("savant_gf", game_pk="824807")
    assert d.parts[-2:] == ("savant_gf", "game_pk=824807")


def test_write_bytes_gz_lands_payload_unchanged(tmp_path):
    import gzip

    body = "a,b\n1,2\n".encode()
    path = bronze.write_bytes_gz(tmp_path / "savant_bat" / "game_pk=1", body, "data.csv.gz")
    assert path.name == "data.csv.gz"
    assert gzip.open(path).read() == body
