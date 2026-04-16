"""
Tests for gcs module.
"""

import pytest
import tenacity
from unittest.mock import patch, MagicMock
import google.api_core.exceptions

from src.gcs import upload_to_gcs, check_gcs_access, copy_blob_in_gcs, download_from_gcs


class TestUploadToGCS:
    """Tests for upload_to_gcs function."""

    @patch("src.gcs.GCS_BUCKET_NAME", "test-bucket")
    @patch("src.gcs.storage.Client")
    def test_upload_to_gcs_success(self, mock_client_class, mock_environment_variables, caplog):
        """Test successfully uploading a file to GCS."""
        import logging

        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value = mock_bucket
        mock_bucket.blob.return_value = mock_blob
        mock_client_class.return_value = mock_client

        with caplog.at_level(logging.INFO, logger="src.gcs"):
            result = upload_to_gcs("local_file.mp4", "remote_file.mp4")

        assert result is True
        mock_blob.upload_from_filename.assert_called_once_with("local_file.mp4")
        assert "File local_file.mp4 uploaded to test-bucket/remote_file.mp4" in caplog.text

    @patch("src.gcs.GCS_BUCKET_NAME", None)
    def test_upload_to_gcs_no_bucket_name(self, mock_environment_variables, caplog):
        """Test that bucket name is missing."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.gcs"):
            result = upload_to_gcs("local_file.mp4", "remote_file.mp4")

        assert result is False
        assert "GCS_BUCKET_NAME is not set" in caplog.text

    @patch("src.gcs.GCS_BUCKET_NAME", "test-bucket")
    @patch("src.gcs.storage.Client")
    def test_upload_to_gcs_failure(self, mock_client_class, mock_environment_variables, caplog):
        """Test upload failure."""
        import logging

        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value = mock_bucket
        mock_bucket.blob.return_value = mock_blob
        mock_blob.upload_from_filename.side_effect = ValueError("Upload failed")
        mock_client_class.return_value = mock_client

        with caplog.at_level(logging.ERROR, logger="src.gcs"):
            with pytest.raises(ValueError):
                upload_to_gcs("local_file.mp4", "remote_file.mp4")

        assert "Failed to upload local_file.mp4 to GCS: Upload failed" in caplog.text

    @patch("src.gcs.GCS_BUCKET_NAME", "test-bucket")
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

        with pytest.raises(tenacity.RetryError):
            upload_to_gcs("local_file.mp4", "remote_file.mp4")

        # Should have retried multiple times
        assert mock_blob.upload_from_filename.call_count > 1


class TestCopyBlobInGCS:
    """Tests for copy_blob_in_gcs function."""

    @patch("src.gcs.GCS_BUCKET_NAME", "test-bucket")
    @patch("src.gcs.storage.Client")
    def test_copy_blob_success(self, mock_client_class, mock_environment_variables, caplog):
        """Test successfully copying a blop in GCS."""
        import logging

        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_client.bucket.return_value = mock_bucket
        mock_client_class.return_value = mock_client

        with caplog.at_level(logging.INFO, logger="src.gcs"):
            result = copy_blob_in_gcs("source.mp4", "dest.mp4")

        assert result is True
        mock_bucket.copy_blob.assert_called_once()
        assert "Copied source.mp4 to dest.mp4" in caplog.text
        assert "test-bucket" in caplog.text

    @patch("src.gcs.GCS_BUCKET_NAME", None)
    def test_copy_blob_no_bucket_name(self, mock_environment_variables, caplog):
        """Test that bucket name is missing."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.gcs"):
            result = copy_blob_in_gcs("source.mp4", "dest.mp4")

        assert result is False
        assert "GCS_BUCKET_NAME is not set" in caplog.text

    @patch("src.gcs.GCS_BUCKET_NAME", "test-bucket")
    @patch("src.gcs.storage.Client")
    def test_copy_blob_failure(self, mock_client_class, mock_environment_variables, caplog):
        """Test copy failure."""
        import logging

        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_bucket.copy_blob.side_effect = ValueError("Copy failed")
        mock_client.bucket.return_value = mock_bucket
        mock_client_class.return_value = mock_client

        with caplog.at_level(logging.ERROR, logger="src.gcs"):
            with pytest.raises(ValueError):
                copy_blob_in_gcs("source.mp4", "dest.mp4")

        assert "Failed to copy source.mp4 to dest.mp4: Copy failed" in caplog.text

    @patch("src.gcs.GCS_BUCKET_NAME", "test-bucket")
    @patch("src.gcs.storage.Client")
    def test_copy_blob_retry_on_api_error(
        self, mock_client_class, mock_environment_variables
    ):
        """Test that function retries on GoogleAPICallError."""
        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_bucket.copy_blob.side_effect = (
            google.api_core.exceptions.GoogleAPICallError("API error")
        )
        mock_client.bucket.return_value = mock_bucket
        mock_client_class.return_value = mock_client

        with pytest.raises(tenacity.RetryError):
            copy_blob_in_gcs("source.mp4", "dest.mp4")

        assert mock_bucket.copy_blob.call_count > 1


class TestDownloadFromGCS:
    """Tests for download_from_gcs function."""

    @patch("src.gcs.GCS_BUCKET_NAME", "test-bucket")
    @patch("src.gcs.storage.Client")
    def test_download_success(self, mock_client_class, mock_environment_variables, caplog):
        """Test successfully downloading a blob from GCS."""
        import logging

        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value = mock_bucket
        mock_bucket.blob.return_value = mock_blob
        mock_client_class.return_value = mock_client

        with caplog.at_level(logging.INFO, logger="src.gcs"):
            result = download_from_gcs("remote.mp4", "/tmp/local.mp4")

        assert result is True
        mock_blob.download_to_filename.assert_called_once_with("/tmp/local.mp4")
        assert "Downloaded test-bucket/remote.mp4 to /tmp/local.mp4" in caplog.text

    @patch("src.gcs.GCS_BUCKET_NAME", None)
    def test_download_no_bucket_name(self, mock_environment_variables, caplog):
        """Test that bucket name is missing."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.gcs"):
            result = download_from_gcs("remote.mp4", "/tmp/local.mp4")

        assert result is False
        assert "GCS_BUCKET_NAME is not set" in caplog.text

    @patch("src.gcs.GCS_BUCKET_NAME", "test-bucket")
    @patch("src.gcs.storage.Client")
    def test_download_failure(self, mock_client_class, mock_environment_variables, caplog):
        """Test donwload failure."""
        import logging

        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value = mock_bucket
        mock_bucket.blob.return_value = mock_blob
        mock_blob.download_to_filename.side_effect = ValueError("Download failed")
        mock_client_class.return_value = mock_client

        with caplog.at_level(logging.ERROR, logger="src.gcs"):
            with pytest.raises(ValueError):
                download_from_gcs("remote.mp4", "/tmp/local.mp4")

        assert "Failed to download remote.mp4 from GCS: Download failed" in caplog.text

    @patch("src.gcs.GCS_BUCKET_NAME", "test-bucket")
    @patch("src.gcs.storage.Client")
    def test_download_retry_on_api_error(
        self, mock_client_class, mock_environment_variables
    ):
        """Test that function retries on GoogleAPICallError."""
        mock_client = MagicMock()
        mock_bucket = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value = mock_bucket
        mock_bucket.blob.return_value = mock_blob
        mock_blob.download_to_filename.side_effect = (
            google.api_core.exceptions.GoogleAPICallError("API error")
        )
        mock_client_class.return_value = mock_client

        with pytest.raises(tenacity.RetryError):
            download_from_gcs("remote.mp4", "/tmp/local.mp4")

        assert mock_blob.download_to_filename.call_count > 1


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
        assert "Connection error" in result
