# IGC2STL

Turn a glider flight log into a 3D terrain model. Upload an `.igc` file, inspect
the terrain and flight track in the browser, and download both STL parts in a
ZIP for 3D printing.

## Requirements

- Python 3.10 or newer
- Internet access to download terrain elevation tiles and the browser preview libraries

Install the dependencies with the same Python interpreter you will use to run
the app:

```powershell
python -m pip install -r requirements.txt
```

For example, to use a specific Python installation on Windows:

```powershell
& 'C:\Users\katia\AppData\Local\Programs\Python\Python314\python.exe' -m pip install -r requirements.txt
```

## Start the website

```powershell
python app.py
```

The app opens `http://127.0.0.1:8000` in your browser. Choose or drag in an IGC
file, choose whether to include a nameplate, generate the model, and rotate the
two-color 3D preview. The ZIP download contains `terrain.stl` (with a recess)
and `track.stl` (the matching insert), so the route can be printed in a
different color. The route recess is enlarged by 0.2 mm for print fit.

If you choose a nameplate, its lettering is embossed on the terrain in the
lower-right corner and uses the same Mona Sans Medium font as `club-skyline`.
Pilot, date in `MM/DD/YYYY`, duration, and distance are pre-filled from the IGC
but can all be edited; choose which values to include, or check **Outro** and
enter up to 40 characters of your own text. The app accepts files up to 15 MB.
Press `Ctrl+C` in the terminal to stop the server.

The app runs locally on your computer. Flight files are processed by the local
server and are not uploaded to WeGlide. Elevation tiles are downloaded from
AWS Terrain Tiles and cached in the `elevation` folder; generated models are
saved in `generated`.

## Deploy on Render

Create a Python **Web Service** connected to this repository. Use
`pip install -r requirements.txt` as the build command and `python app.py` as
the start command. Select the Free instance if you want to use the free plan.
The Render URL serves both the website and its Python API; GitHub Pages is not
needed. See [Render's free service limits](https://render.com/docs/free).

On Render, flight files are sent to the hosted server for processing, rather
than processed locally. Generated models and cached elevation data are temporary
and are lost when the service restarts, redeploys, or spins down. Download the
ZIP promptly. The free instance's resources may not be sufficient for every
flight. Terrain resolution is reduced on Render to lower memory use; local
generation retains its original resolution.

The bundled Mona Sans Medium font is licensed under the SIL Open Font License;
see [fonts/OFL.txt](./fonts/OFL.txt) and [fonts/NOTICE](./fonts/NOTICE).

## Tests

```powershell
python -m unittest discover -s tests -v
```
