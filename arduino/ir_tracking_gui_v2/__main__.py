"""Entry point: from the arduino/ directory run ``python -m ir_tracking_gui_v2``.

Install deps first::

    cd arduino
    pip install -r ir_tracking_gui_v2/requirements.txt
    python -m ir_tracking_gui_v2
"""

from ir_tracking_gui_v2.app import main

if __name__ == "__main__":
    main()
