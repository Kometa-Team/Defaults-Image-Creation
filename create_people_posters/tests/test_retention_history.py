"""Historical receipt verification does not grant live cleanup authority."""
import subprocess
from unittest.mock import patch

import pytest

from create_people_posters import retention_history as history


def test_changed_receipt_fails_closed():
    with patch.object(history, 'PIN', '0' * 64):
        with pytest.raises(ValueError, match='receipt'):
            history.verify_historical_retention()


@pytest.mark.parametrize('kind', ['bytes', 'mode'])
def test_changed_historical_object_fails_closed(kind):
    original = subprocess.check_output

    def changed(args, **kwargs):
        result = original(args, **kwargs)
        if kind == 'bytes' and 'show' in args and not args[-1].endswith(':'+history.RECEIPT):
            return result + b'tampered'
        if kind == 'mode' and 'ls-tree' in args and result:
            return result.replace(b'100644 blob ', b'120000 blob ', 1)
        return result

    with patch.object(history.subprocess, 'check_output', side_effect=changed):
        with pytest.raises(ValueError, match='Historical|historical'):
            history.verify_historical_retention()
