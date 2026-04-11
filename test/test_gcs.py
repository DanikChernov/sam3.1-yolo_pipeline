"""
Tests for gcs module.
"""

import pytest
from unittest.mock import patch, MagicMock, Mock
from google.cloud import storage
import google.api_core.exceptions

from src.gcs import upload_to_gcs, check_gcs_access


class TestUploadToGCS:
    """Tests for upload_to_gcs function."""

    @patch("src.gcs.storage.Client")
    def test_upload_to_gcs_success(self, mock_client_class, mock_environment_variables):
        """Test successfully uploading a file to GCS."""
        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value = mock_bucket
        mock_bucket.blob.return_value = mock_blob
        mock_client_class.return_value = mock_client

        result = upload_to_gcs("local_file.mp4", "remote_file.mp4")

        assert result is True
        mock_blob.upload_from_filename.assert_called_once_with("local_file.mp4")

    @patch("src.gcs.storage.Client")
    def test_upload_to_gcs_failure(self, mock_client_class, mock_environment_variables):
        """Test upload failure."""
        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value = mock_bucket
        mock_bucket.blob.return_value = mock_blob
        mock_blob.upload_from_filename.side_effect = Exception("Upload failed")
        mock_client_class.return_value = mock_client

        with pytest.raises(Exception):
            upload_to_gcs("local_file.mp4", "remote_file.mp4")

    @patch("src.gcs.storage.Client")
    def test_upload_to_gcs_retry_on_api_error(
        self, mock_client_class, mock_environment_variables
    ):
        """Test that function retries on GoogleAPICallError."""
        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value = mock_bucket
        mock_bucket.blob.return_value = mock_blob
        mock_blob.upload_from_filename.side_effect = (
            google.api_core.exceptions.GoogleAPICallError("API error")
        )
        mock_client_class.return_value = mock_client

        with pytest.raises(google.api_core.exceptions.GoogleAPICallError):
            upload_to_gcs("local_file.mp4", "remote_file.mp4")

        # Should have retried multiple times
        assert mock_blob.upload_from_filename.call_count > 1


class TestCheckGCSAccess:
    """Tests for check_gcs_access function."""

    @patch("src.gcs.storage.Client")
    def test_check_gcs_access_connected(
        self, mock_client_class, mock_environment_variables
    ):
        """Test checking GCS access when bucket exists."""
        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_bucket.exists.return_value = True
        mock_client.bucket.return_value = mock_bucket
        mock_client_class.return_value = mock_client

        result = check_gcs_access()

        assert result == "connected"

    @patch("src.gcs.storage.Client")
    def test_check_gcs_access_bucket_not_found(
        self, mock_client_class, mock_environment_variables
    ):
        """Test checking GCS access when bucket doesn't exist."""
        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_bucket.exists.return_value = False
        mock_client.bucket.return_value = mock_bucket
        mock_client_class.return_value = mock_client

        result = check_gcs_access()

        assert result == "bucket_not_found"

    @patch("src.gcs.storage.Client")
    def test_check_gcs_access_error(
        self, mock_client_class, mock_environment_variables
    ):
        """Test checking GCS access when an error occurs."""
        mock_client = MagicMock()
        mock_client.bucket.side_effect = Exception("Connection error")
        mock_client_class.return_value = mock_client

        result = check_gcs_access()

        assert result.startswith("error:")
