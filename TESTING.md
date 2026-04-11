# Testing Guide for vision-core

This document provides an overview of the comprehensive test suite for the vision-core project.

## Overview

The test suite provides comprehensive coverage of all key functionality in the vision-core project, including:

- **Data Models**: Pydantic models and SQLAlchemy ORM models
- **Geographic Utilities**: Location parsing, distance calculations, trajectory conversion
- **Trajectory Analysis**: Stop detection using DBSCAN clustering
- **Database Operations**: CRUD operations with retry logic
- **Cloud Services**: GCS uploads, Pub/Sub message processing
- **API Integration**: Samsara API video retrieval
- **Flask Application**: HTTP endpoints and health checks

## Quick Start

### Install Dependencies
```bash
pip install -r requirements.txt
```

### Run All Tests
```bash
pytest
```

### Run Tests with Coverage
```bash
pytest --cov=src --cov-report=html --cov-report=term
```

View the HTML report:
```bash
open htmlcov/index.html  # macOS
```

## Test Coverage

The test suite aims for **80%+ code coverage**. Coverage is automatically measured and reported when running tests.

### Current Coverage Targets

- **Unit Tests**: Test individual functions and classes in isolation
- **Integration Tests**: Test interactions between components (marked with `@pytest.mark.integration`)
- **Edge Cases**: Test error conditions, boundary cases, and failure scenarios
- **Mocking**: External dependencies (databases, APIs, cloud services) are mocked

## Test Organization

### Test Files

| File | Module Tested | Key Functionality |
|------|--------------|-------------------|
| `test_data_models.py` | `data_models.py` | Pydantic validation, SQLAlchemy models |
| `test_geo_utils.py` | `geo_utils.py` | EWKB parsing, distance calculations, DataFrame conversion |
| `test_trajectory_stop_detection.py` | `trajectory_stop_detection.py` | DBSCAN clustering, stop filtering, merging |
| `test_db.py` | `db.py` | Database queries, retry logic, session management |
| `test_gcs.py` | `gcs.py` | GCS uploads, bucket access checks |
| `test_retrieval_interface_samsara.py` | `retrieval_interface_samsara.py` | Video requests, media metadata, downloads |
| `test_pubsub.py` | `pubsub.py` | Message processing, callback handling |
| `test_health_check.py` | `health_check.py` | Health check endpoints, environment validation |
| `test_main.py` | `main.py` | Flask routes, video check endpoint |

### Test Fixtures

Shared fixtures in `conftest.py`:
- Sample data (work orders, GPS locations, trajectories)
- Mock objects (database sessions, GCS clients, Pub/Sub subscribers)
- Environment variable mocks

## Running Specific Tests

### By File
```bash
pytest test/test_geo_utils.py
```

### By Class
```bash
pytest test/test_geo_utils.py::TestHaversineDistance
```

### By Function
```bash
pytest test/test_geo_utils.py::TestHaversineDistance::test_distance_same_point
```

### By Marker
```bash
pytest -m unit        # Run only unit tests
pytest -m integration # Run only integration tests
pytest -m "not slow" # Skip slow tests
```

## Test Configuration

### pytest.ini
- Test discovery patterns
- Coverage settings
- Output formatting
- Markers for test categorization

### .coveragerc
- Source code paths
- Files/patterns to exclude
- Report formatting options
- Minimum coverage threshold (80%)

## Writing New Tests

### Best Practices

1. **Naming**: Use descriptive names: `test_<function>_<scenario>`
2. **Isolation**: Each test should be independent
3. **Mocking**: Mock external dependencies (databases, APIs, cloud services)
4. **Coverage**: Test both success and failure paths
5. **Fixtures**: Reuse fixtures from `conftest.py`
6. **Assertions**: Use clear, specific assertions

### Example Test Structure

```python
class TestMyFunction:
    """Tests for my_function."""
    
    def test_my_function_success(self, mock_dependency):
        """Test successful execution."""
        mock_dependency.return_value = "expected"
        result = my_function("input")
        assert result == "expected"
    
    def test_my_function_error(self, mock_dependency):
        """Test error handling."""
        mock_dependency.side_effect = Exception("Error")
        with pytest.raises(Exception):
            my_function("input")
```

## Continuous Integration

Tests should be integrated into CI/CD pipelines:

1. **Run on every commit**: Catch regressions early
2. **Enforce coverage threshold**: Fail if coverage drops below 80%
3. **Parallel execution**: Use `pytest-xdist` for faster runs
4. **Report coverage**: Upload coverage reports to services like Codecov

### Example CI Configuration

```yaml
# .github/workflows/test.yml
- name: Run tests
  run: |
    pytest --cov=src --cov-report=xml --cov-report=term
    
- name: Check coverage
  run: |
    pytest --cov=src --cov-fail-under=80
```

## Troubleshooting

### Import Errors
Ensure you're running from the project root:
```bash
cd /path/to/vision-core
pytest
```

### Missing Dependencies
Install all dependencies:
```bash
pip install -r requirements.txt
```

### Database Connection Errors
Database tests use mocking - no actual connection needed. Check mock configuration if errors occur.

### Coverage Not Increasing
- Ensure new code paths are tested
- Check that mocks aren't skipping code execution
- Verify `.coveragerc` includes your source files

## Coverage Reports

### Terminal Report
Shows coverage summary in terminal:
```bash
pytest --cov=src --cov-report=term
```

### HTML Report
Detailed interactive report:
```bash
pytest --cov=src --cov-report=html
open htmlcov/index.html
```

### XML Report
For CI/CD integration:
```bash
pytest --cov=src --cov-report=xml
# Generates coverage.xml
```

## Test Metrics

### Coverage Goals
- **Overall**: 80%+ line coverage
- **Critical paths**: 90%+ coverage
- **Error handling**: All error paths tested

### Current Status
Run tests with coverage to see current metrics:
```bash
pytest --cov=src --cov-report=term-missing
```

This shows:
- Overall coverage percentage
- Per-file coverage
- Missing lines (lines not covered)

## Additional Resources

- [pytest Documentation](https://docs.pytest.org/)
- [pytest-cov Documentation](https://pytest-cov.readthedocs.io/)
- [Python Testing Best Practices](https://docs.python-guide.org/writing/tests/)
