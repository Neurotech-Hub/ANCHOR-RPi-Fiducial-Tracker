"""Entry point: from the arduino/ directory run ``python -m ir_tracking_gui_v1``.

Install deps first::

    cd arduino
    pip install -r ir_tracking_gui_v1/requirements.txt
    python -m ir_tracking_gui_v1
"""

from ir_tracking_gui_v1.app import main

if __name__ == "__main__":
    main()
