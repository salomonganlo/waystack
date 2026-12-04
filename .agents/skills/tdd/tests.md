# Good and Bad Tests

## Good Tests

**Integration-style**: Test through real interfaces, not mocks of internal parts.

```python
# GOOD: Tests observable behavior
def test_gap_lists_skills_missing_for_goal(client: TestClient):
    client.post("/profile/skills", data={"skill": "python", "level": "advanced"})
    client.post("/profile/goal", data={"kind": "stack", "target": "fastapi"})

    response = client.get("/gap")

    assert response.status_code == 200
    assert "Pydantic" in response.text
```

Characteristics:

- Tests behavior users/callers care about
- Uses public API only (the routes, or a module's public functions)
- Survives internal refactors
- Describes WHAT, not HOW
- One logical assertion per test

## Bad Tests

**Implementation-detail tests**: Coupled to internal structure.

```python
# BAD: Tests implementation details
def test_build_path_calls_ranker():
    with patch("app.path.service._rank_steps") as ranker:
        build_path(profile, goal)
    ranker.assert_called_once_with(profile.skills)
```

Red flags:

- Mocking internal collaborators
- Testing private (`_underscored`) functions
- Asserting on call counts/order
- Test breaks when refactoring without behavior change
- Test name describes HOW not WHAT
- Verifying through external means instead of interface

```python
# BAD: Bypasses interface to verify
def test_add_custom_skill_saves_row(client: TestClient, session: Session):
    client.post("/profile/skills", data={"skill": "Rust"})
    row = session.exec(select(CustomSkill).where(CustomSkill.name == "Rust")).first()
    assert row is not None

# GOOD: Verifies through interface
def test_custom_skill_shows_on_profile(client: TestClient):
    client.post("/profile/skills", data={"skill": "Rust"})
    assert "Rust" in client.get("/profile").text
```

**Tautological tests**: Expected value restates the implementation, so the test passes by construction.

```python
# BAD: Expected value is recomputed the way the code computes it
def test_total_hours_sums_steps():
    steps = [Step(hours=10), Step(hours=5)]
    expected = sum(s.hours for s in steps)
    assert total_hours(steps) == expected

# GOOD: Expected value is an independent, known literal
def test_total_hours_sums_steps():
    assert total_hours([Step(hours=10), Step(hours=5)]) == 15
```

## Fixtures

Share setup through `conftest.py` fixtures, not helper classes. A typical `client` fixture gives each test a fresh in-memory database and fake settings:

```python
@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    def get_test_session():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = get_test_session
    app.dependency_overrides[get_settings] = lambda: Settings(api_key="test-key")
    yield TestClient(app)
    app.dependency_overrides.clear()
```
