"""Entry point: from the arduino/ directory run ``python -m as7341_gui``.

Install deps first::

    cd arduino
    pip install -r as7341_gui/requirements.txt
    python -m as7341_gui
"""

from as7341_gui.app import main

if __name__ == "__main__":
    main()
