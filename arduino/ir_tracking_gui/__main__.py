"""Entry point: from the arduino/ directory run ``python -m ir_tracking_gui``.

Install deps first::

    cd arduino
    pip install -r ir_tracking_gui/requirements.txt
    python -m ir_tracking_gui
"""

from ir_tracking_gui.app import main

if __name__ == "__main__":
    main()
