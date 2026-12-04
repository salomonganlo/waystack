# When to Mock

Mock at **system boundaries** only:

- External APIs (the LLM provider, email, etc.)
- Databases (sometimes - prefer an in-memory SQLite test DB)
- Time/randomness
- File system (sometimes - prefer pytest's `tmp_path`)

Don't mock:

- Your own classes/modules
- Internal collaborators
- Anything you control

## Designing for Mockability

At system boundaries, design interfaces that are easy to mock:

**1. Use dependency injection**

Pass external dependencies in rather than creating them internally. In FastAPI, that means `Depends`, so a test swaps them with `app.dependency_overrides`:

```python
# Easy to mock: settings and the provider are injected
def get_llm(settings: Annotated[Settings, Depends(get_settings)]) -> LLMProvider:
    return ChatProvider(api_key=settings.api_key)

@router.post("/path/explain")
def explain(path_id: int, llm: Annotated[LLMProvider, Depends(get_llm)]): ...

# Hard to mock: reads the environment and builds the client inline
@router.post("/path/explain")
def explain(path_id: int):
    llm = ChatProvider(api_key=os.environ["API_KEY"])
    ...
```

Config always comes from the pydantic-settings `Settings`, never `os.environ`. Tests inject `Settings(api_key="test-key")`, an obviously fake value.

Swap the boundary with a fake in the test, for example a provider that always fails, to prove the deterministic fallback:

```python
class FailingLLM:
    def explain(self, path: Path) -> str:
        raise TimeoutError("provider down")

def test_path_still_shown_when_llm_fails(client: TestClient):
    app.dependency_overrides[get_llm] = FailingLLM
    response = client.post("/path/explain", data={"path_id": 1})
    assert response.status_code == 200
    assert "AI unavailable" in response.text
```

For things that aren't dependencies (time, env-free module globals), use pytest's `monkeypatch` fixture, e.g. `monkeypatch.setattr("app.progress.service.now", lambda: FIXED_NOW)`.

**2. Prefer SDK-style interfaces over generic fetchers**

Create specific methods for each external operation instead of one generic method with conditional logic:

```python
# GOOD: Each method is independently fakeable
class LLMProvider(Protocol):
    def explain(self, path: Path) -> str: ...
    def suggest_steps(self, gap: Gap) -> list[Step]: ...

# BAD: Faking requires conditional logic inside the fake
class LLMProvider(Protocol):
    def call(self, prompt_name: str, **kwargs: Any) -> Any: ...
```

The SDK approach means:
- Each fake returns one specific shape
- No conditional logic in test setup
- Easier to see which operations a test exercises
- Type safety per operation (pyright checks the fake against the `Protocol`)
