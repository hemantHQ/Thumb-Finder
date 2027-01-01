# Thumb Finder v2.0

A desktop app for finding movie thumbnails on YouTube and editing one image at a time.

## Run from source

Install Python 3.12 or 3.13 and run python -m pip install -r requirements.txt, then python run_app.py.

On Windows, double-click Run_Thumb_Finder_Debug.bat after installing dependencies. The launcher uses a local .venv if present.

## Search

1. GitHub release builds can bundle two YouTube API keys from repository Actions secrets and rotate to the second when the first reaches its quota. Settings has one key field; the Integrations button shows how to create a key in Google Cloud and links to the YouTube Data API and credentials pages. If the active key reaches its daily limit, Thumb Finder asks for a replacement and retries the search. When running from source, set one key in Settings or use YOUTUBE_API_KEY_1 and YOUTUBE_API_KEY_2.
2. Search by movie title, actor, or YouTube video URL. Choose a category, region, result language, translation source, and video or channel results.
3. Video cards offer Download for the original thumbnail and Edit to open that thumbnail in the editor.
4. Channel results can open a channel's popular videos. Search uses YouTube Data API results, which can differ from results shown in a browser with a VPN.

## Edit

Open an image from Search, use **Open image**, drag a file onto the editor preview, or choose **Import link** and paste a YouTube video URL. Import link fetches the highest valid YouTube thumbnail size without using a YouTube API key. An untouched JPEG keeps its original bytes. Edited exports keep the source's full 16:9 resolution (with a 1280×720 minimum) instead of shrinking every image to 1280×720.

- Image Correction includes Auto Adjust and Manual Adjust controls for crop, light, color, sharpness, title, and quality.
- Text Remover uses the Moebius inpainting model. On first use it downloads about 1.24 GB. Drag a rectangle around text, then choose Remove. Each repair is an undoable layer. The quality model runs 20 denoising steps and can take several minutes on CPU.
- Image Enhancer uses SwinIR-M x4 for real-world image restoration and YuNet for face detection. It blends a centered detail pass over detected faces. Choose 4K or 8K and set AI intensity before enhancing. The 8K option enlarges the result to 7680 × 4320. The first setup downloads about 69 MB of model files. SwinIR can take longer on CPU than the previous enhancer.
- On Apple Silicon, enhancement uses Core ML when the installed ONNX Runtime provides it. The first run can take longer while Core ML compiles the model. Compiled data is cached beside the model and removed when you delete the enhancer in Settings. CPU processing remains available if Core ML is unavailable or fails. Mac enhancement limits its working input to 1280 pixels wide to reduce memory and processing time. The 8K output uses 4K intermediate adjustments to reduce memory usage.
- **Remove black borders** detects solid black bars at the image edges and uses the inpainting model to rebuild those strips while keeping the image dimensions. Check the detected region before applying it; a naturally dark scene can look like a border.
- Open Settings → Offline AI models → Manage downloads to remove a model. Thumb Finder offers to download it again the next time you use that tool.

After setup, text removal and enhancement run on the device. The first model setup also installs a shared ONNX Runtime and OpenCV engine. Packaged Mac builds include a native Apple Silicon runtime. Windows test builds include the AI engine in the EXE. Model sources are [Moebius ONNX](https://huggingface.co/simonw/Moebius-ONNX), [SwinIR ONNX](https://huggingface.co/Tomoali/SwinIR-M-x4-realSR-onnx), and [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet). Face detection does not identify people.

## Create

Create generates 16:9 images locally through ComfyUI. Install ComfyUI, open **Create → Choose ComfyUI folder**, and select its folder containing `main.py`. The app can start its local ComfyUI Python environment and download the selected model files into that folder. Z Image Turbo is selected by default; FLUX.2 [klein] 4B and RealVisXL V5.0 (SDXL) are available as separate downloads. You can delete each model from the same panel. Z Image needs about 20 GB of model files, FLUX.2 about 13 GB, and RealVisXL about 7 GB; ComfyUI may also need additional working space and memory. Model downloads come from their Hugging Face repositories. [Z Image Turbo](https://huggingface.co/Comfy-Org/Z-Image-Turbo) and [FLUX.2 [klein] 4B](https://huggingface.co/black-forest-labs/FLUX.2-klein-4B) use Apache 2.0 weights; [RealVisXL V5.0](https://huggingface.co/SG161222/RealVisXL_V5.0) uses OpenRAIL++. Read each model's current license before commercial use. References can be attached; FLUX.2 uses reference guidance, while Z Image and RealVisXL use image-to-image guidance. Generated PNGs are saved in the Create queue and can be sent to Edit.
## Apple Silicon packaging

One arm64 build targets Apple Silicon Mac minis, including M4. The workflow builds on a macOS 15 arm64 runner, signs the bundle ad hoc through PyInstaller, and includes the Thumb Finder icon in Finder and the Dock. Finder reports version 2.0. The bundle leaves the optional AI runtime outside the app to reduce its size. Before uploading, the workflow extracts the ZIP, checks the executable architecture, validates the code signature and icon, and opens the packaged app through the native Qt macOS platform to check startup and preview rendering.

### Publish using GitHub Desktop

1. In GitHub Desktop, open your existing local `hemantHQ/Thumb-Finder` repository or use **File → Clone repository**. Copy the contents of the extracted source folder into the clone, including `.github` and `packaging`. Keep the repository's existing `latest.json` and `latest-v2.json` if present. The release workflow maintains those files.
2. Review **Changes**, commit to the intended branch, and click **Push origin**. If you are working on a separate branch, merge it into the default branch before running the workflow from the Actions page.
3. Pushing to the default branch automatically starts the build. After both jobs pass, the ZIP appears in **Releases → Assets**. The app and release title use **v2.0**. GitHub assigns a build number automatically, for example `Thumb-Finder-v2.0-build-12-macOS-arm64.zip`. The first v2 release also publishes a transition build for existing v1 installations.
4. For a manual artifact-only test build, go to **Actions → Build Thumb Finder for Apple Silicon → Run workflow** and uncheck the publish option. Find the ZIP under **Artifacts**. Test the exact ZIP on each Mac you list as tested. The publish job preserves existing assets and does not make an older build the latest release.

### Install on a Mac

Extract the ZIP, drag **Thumb Finder.app** into **Applications**, and open it there. Ad-hoc signing allows the native Apple Silicon code to load. Apple Gatekeeper can still show a first-launch warning for an unnotarized download. If you trust and have verified this build, try opening it once and use **System Settings → Privacy & Security → Open Anyway** if Apple offers it. If the app actually launches and then quits unexpectedly, save the macOS crash report so the startup failure can be diagnosed. [Apple's app-opening guidance](https://support.apple.com/en-us/102445)

For automatic Search setup, add `YOUTUBE_API_KEY_1` and `YOUTUBE_API_KEY_2` as repository secrets under **Settings → Secrets and variables → Actions**. Release builds require two distinct keys and verify that both load from the packaged app. YouTube quotas are per Google Cloud project, so keys from the same project share a quota. Bundled keys can be extracted from the published app and used by others. Use dedicated release keys restricted to YouTube Data API v3.

### Update in the Mac app

Install Thumb Finder into your Mac's **Applications** folder. At every launch, Thumb Finder checks `hemantHQ/Thumb-Finder` before opening. If GitHub lists a newer build, the app downloads and verifies the release ZIP automatically, then asks you to restart to install it. The **Check for updates** button also downloads a new build and asks whether to restart. If GitHub cannot be reached at launch, the app stays locked and offers Retry or Exit. The release workflow updates `latest-v2.json` after publishing the Mac ZIP. It also publishes a one-time v1 transition release and updates `latest.json` so existing v1 installations can move to v2. Settings and downloaded models live outside the app bundle. macOS can still ask you to approve an unnotarized update.

## Checks

```sh
python -m compileall -q run_app.py thumb_finder tests
python -m unittest discover -s tests
```

