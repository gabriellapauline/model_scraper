"""Unit tests for downloader module — StateManager persistence and dry-run."""

from pathlib import Path

import pytest

from downloader import StateManager


class TestStateManager:
    """State persistence for resuming interrupted scrapes."""

    def test_initially_not_done(self, tmp_path):
        """New StateManager with no file should have nothing marked done."""
        state_file = tmp_path / "test_state.json"
        sm = StateManager(state_file)
        assert sm.is_model_done("nonexistent") is False
        assert sm.is_work_done("nonexistent", "/work/test") is False

    def test_save_load(self, tmp_path):
        """Mark work/model done, save, reload, verify persistence."""
        state_file = tmp_path / "test_state.json"
        sm = StateManager(state_file)
        sm.mark_work_done("jiahui-zhang", "/work/test", 5)
        sm.mark_model_done("jiahui-zhang")
        sm.save()

        sm2 = StateManager(state_file)
        sm2.load()
        assert sm2.is_work_done("jiahui-zhang", "/work/test") is True
        assert sm2.is_model_done("jiahui-zhang") is True

    def test_multiple_models(self, tmp_path):
        """State tracks multiple models independently."""
        state_file = tmp_path / "test_state.json"
        sm = StateManager(state_file)
        sm.mark_model_done("model-a")
        sm.mark_model_done("model-b")
        sm.save()

        sm2 = StateManager(state_file)
        sm2.load()
        assert sm2.is_model_done("model-a") is True
        assert sm2.is_model_done("model-b") is True

    def test_multiple_works_per_model(self, tmp_path):
        """Multiple works tracked under same model."""
        state_file = tmp_path / "test_state.json"
        sm = StateManager(state_file)
        sm.mark_work_done("jiahui-zhang", "/work/vogue", 3)
        sm.mark_work_done("jiahui-zhang", "/work/balenciaga", 5)
        sm.save()

        sm2 = StateManager(state_file)
        sm2.load()
        assert sm2.is_work_done("jiahui-zhang", "/work/vogue") is True
        assert sm2.is_work_done("jiahui-zhang", "/work/balenciaga") is True

    def test_partial_work_done_not_model_done(self, tmp_path):
        """Model not considered done until explicitly marked."""
        state_file = tmp_path / "test_state.json"
        sm = StateManager(state_file)
        sm.mark_work_done("jiahui-zhang", "/work/vogue", 3)
        sm.save()

        sm2 = StateManager(state_file)
        sm2.load()
        assert sm2.is_work_done("jiahui-zhang", "/work/vogue") is True
        assert sm2.is_model_done("jiahui-zhang") is False

    def test_load_nonexistent_file_does_not_crash(self, tmp_path):
        """Loading from a file that doesn't exist uses default state."""
        state_file = tmp_path / "nonexistent.json"
        sm = StateManager(state_file)
        sm.load()  # should not raise
        assert sm.is_model_done("anything") is False

    def test_save_creates_file(self, tmp_path):
        """Saving state actually writes the file to disk."""
        state_file = tmp_path / "test_state.json"
        sm = StateManager(state_file)
        sm.mark_model_done("test-model")
        sm.save()
        assert state_file.exists()
        assert state_file.stat().st_size > 0

    def test_get_progress(self, tmp_path):
        """get_progress returns summary counts."""
        state_file = tmp_path / "test_state.json"
        sm = StateManager(state_file)
        sm.mark_model_done("model-a")
        sm.mark_work_done("model-b", "/work/x", 5)
        progress = sm.get_progress()
        assert progress["total_models"] == 2
        assert progress["completed_models"] == 1

    def test_default_state_file_path(self):
        """Default state file path should be .scrape_state.json."""
        sm = StateManager()
        assert sm.state_file == Path(".scrape_state.json")
