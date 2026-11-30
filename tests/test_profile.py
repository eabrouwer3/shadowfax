from app.memory.profile import apply_patch, compact, profile_hash, render_for_model


def test_set_nested_value_and_validate_types():
    data, results = apply_patch({}, [{"op": "set", "path": "finances.liquid_savings", "value": 85000}])
    assert data["finances"]["liquid_savings"] == 85000
    assert results[0]["old_value"] is None and results[0]["new_value"] == 85000


def test_append_is_idempotent():
    data, _ = apply_patch({}, [{"op": "append", "path": "criteria.animals", "value": "pigs"}])
    data, results = apply_patch(data, [{"op": "append", "path": "criteria.animals", "value": "pigs"}])
    assert data["criteria"]["animals"] == ["pigs"]
    assert "error" not in results[0]


def test_append_objects_to_lists_and_address_by_index():
    data, _ = apply_patch(
        {},
        [
            {"op": "append", "path": "people", "value": {"name": "Sam", "relationship": "me"}},
            {"op": "set", "path": "people.0.work_location", "value": "Lehi, UT"},
            {"op": "append", "path": "locations", "value": {"name": "Heber City", "status": "favorite"}},
        ],
    )
    assert data["people"][0] == {**data["people"][0], "name": "Sam", "work_location": "Lehi, UT"}
    assert data["locations"][0]["status"] == "favorite"


def test_invalid_value_is_rejected_without_touching_other_ops():
    data, results = apply_patch(
        {},
        [
            {"op": "set", "path": "finances.liquid_savings", "value": "lots"},
            {"op": "set", "path": "goals.budget_max_price", "value": 750000},
        ],
    )
    assert "error" in results[0]
    assert data["finances"]["liquid_savings"] is None
    assert data["goals"]["budget_max_price"] == 750000


def test_bad_enum_and_unknown_section():
    _, results = apply_patch(
        {},
        [
            {"op": "set", "path": "goals.path", "value": "teleport"},
            {"op": "set", "path": "spaceship.size", "value": 1},
        ],
    )
    assert all("error" in r for r in results)


def test_extra_fields_are_allowed():
    data, results = apply_patch({}, [{"op": "set", "path": "criteria.wants_shop_sqft", "value": 1200}])
    assert "error" not in results[0]
    assert data["criteria"]["wants_shop_sqft"] == 1200


def test_remove_list_item_and_field():
    data, _ = apply_patch({}, [{"op": "append", "path": "criteria.animals", "value": "goats"}])
    data, _ = apply_patch(data, [{"op": "remove", "path": "criteria.animals", "value": "goats"}])
    assert data["criteria"]["animals"] == []
    data, _ = apply_patch(data, [{"op": "set", "path": "goals.timeline", "value": "spring"}])
    data, _ = apply_patch(data, [{"op": "remove", "path": "goals.timeline"}])
    assert data["goals"]["timeline"] is None


def test_out_of_range_index_errors():
    _, results = apply_patch({}, [{"op": "set", "path": "people.3.name", "value": "x"}])
    assert "error" in results[0]


def test_compact_and_render():
    assert "empty" in render_for_model({})
    data, _ = apply_patch({}, [{"op": "set", "path": "goals.path", "value": "build"}])
    assert compact(data)["goals"] == {"path": "build"}
    assert profile_hash(data) != profile_hash({})
    assert profile_hash(data) == profile_hash(dict(data))
