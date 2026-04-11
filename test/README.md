# Test Suite for vision-core

This directory contains comprehensive tests for the vision-core project.

## Running Tests

### Run all tests
```bash
pytest
```

### Run with coverage report
```bash
pytest --cov=src --cov-report=html --cov-report=term
```

This will:
- Run all tests
- Generate a coverage report in the terminal
- Generate an HTML coverage report in `htmlcov/index.html`

### Run specific test file
```bash
pytest test/test_geo_utils.py
```

### Run specific test class or function
```bash
pytest test/test_geo_utils.py::TestHaversineDistance
pytest test/test_geo_utils.py::TestHaversineDistance::test_distance_same_point
```

### Run with verbose output
```bash
pytest -v
```

### Run with markers
```bash
pytest -m unit  # Run only unit tests
pytest -m integration  # Run only integration tests
pytest -m "not slow"  # Skip slow tests
```

## Test Coverage

The test suite aims for high code coverage (target: 80%+). Coverage reports are generated automatically when running tests with the `--cov` flag.

### View HTML Coverage Report
```bash
# After running tests with coverage
open htmlcov/index.html  # macOS
# or
xdg-open htmlcov/index.html  # Linux
```

### Coverage Configuration

Coverage settings are configured in `.coveragerc`:
- Source code: `src/`
- Excludes: test files, `__pycache__`, virtual environments
- Minimum coverage threshold: 80% (configured in `pytest.ini`)

## Test Structure

Tests are organized by module:
- `test_data_models.py` - Pydantic models and SQLAlchemy models
- `test_geo_utils.py` - Geographic utilities (parsing, distance calculations)
- `test_trajectory_stop_detection.py` - Stop detection algorithms
- `test_db.py` - Database operations (with mocking)
- `test_gcs.py` - Google Cloud Storage operations (with mocking)
- `test_retrieval_interface_samsara.py` - Samsara API integration (with mocking)
- `test_pubsub.py` - Pub/Sub message processing (with mocking)
- `test_health_check.py` - Health check functionality
- `test_main.py` - Flask application routes

## Test Fixtures

Shared test fixtures are defined in `conftest.py`:
- `sample_work_order_event` - Sample work order event dictionary
- `sample_work_order_event_model` - Validated WorkOrderEvent model
- `mock_db_session` - Mock database session
- `mock_gcs_client` - Mock GCS client
- `mock_pubsub_subscriber` - Mock Pub/Sub subscriber
- `sample_gps_locations` - Sample GPS location data
- `sample_trajectory_dataframe` - Sample trajectory DataFrame
- `mock_samsara_api_response` - Mock Samsara API responses
- `mock_environment_variables` - Mock environment variables

## Writing New Tests

When adding new tests:

1. Follow the naming convention: `test_<module_name>.py`
2. Use descriptive test function names: `test_<function_name>_<scenario>`
3. Use fixtures from `conftest.py` when possible
4. Mock external dependencies (databases, APIs, cloud services)
5. Aim for high coverage of edge cases and error conditions
6. Mark slow tests with `@pytest.mark.slow`
7. Mark integration tests with `@pytest.mark.integration`

## Continuous Integration

Tests should be run in CI/CD pipelines. The coverage threshold is set to 80% - if coverage drops below this, the test run will fail.

## Troubleshooting

### Import errors
If you see import errors, ensure you're running tests from the project root:
```bash
cd /path/to/vision-core
pytest
```

### Missing dependencies
Install test dependencies:
```bash
pip install -r requirements.txt
```

### Database connection errors
Database tests use mocking - no actual database connection is required. If you see connection errors, check that mocks are properly configured.
