import os, uuid, time, base64, asyncio
from typing import Optional
import httpx
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware

AGNES_API_KEY = os.getenv('AGNES_API_KEY', '').strip()
AGNES_BASE = os.getenv('AGNES_BASE_URL', 'https://apihub.agnes-ai.com').rstrip('/')
MODEL = os.getenv('AGNES_VIDEO_MODEL', 'agnes-video-2.5-flash')
ALLOWED_ORIGINS = [x.strip() for x in os.getenv('ALLOWED_ORIGINS', '*').split(',') if x.strip()]

app = FastAPI(title='Magic AI Studio Agnes Backend', version='1.0.0')
app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_credentials=False, allow_methods=['GET','POST','OPTIONS'], allow_headers=['*'])
TASKS = {}

@app.get('/health')
async def health():
    return {'ok': True, 'service': 'Magic AI Studio Agnes backend', 'api_key_configured': bool(AGNES_API_KEY), 'model': MODEL}

async def run_video(task_id: str, prompt: str, mode: str, ratio: str, duration: int, resolution: str, image_data: Optional[str]):
    headers = {'Authorization': f'Bearer {AGNES_API_KEY}', 'Content-Type': 'application/json'}
    payload = {
        'model': MODEL,
        'prompt': prompt,
        'mode': 'img2video' if mode == 'image' else 'text',
        'seconds': str(max(4, min(12, duration))),
        'size': '720P' if MODEL.endswith('flash') else resolution.upper(),
        'aspect_ratio': ratio,
        'n': 1
    }
    if mode == 'image' and image_data:
        payload['first_frame'] = image_data
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            response = await client.post(f'{AGNES_BASE}/v1/videos', headers=headers, json=payload)
            if response.status_code >= 400:
                TASKS[task_id] = {'status':'failed','error':f'Agnes API {response.status_code}: {response.text[:700]}'}
                return
            data = response.json()
            video_id = data.get('video_id') or data.get('id')
            if not video_id:
                TASKS[task_id] = {'status':'failed','error':f'Agnes did not return video_id: {str(data)[:500]}'}
                return
            TASKS[task_id] = {'status':'processing','progress':2,'video_id':video_id}
            for attempt in range(120):
                await asyncio.sleep(5)
                poll = await client.get(f'{AGNES_BASE}/agnesapi', params={'video_id':video_id,'model_name':MODEL}, headers={'Authorization': f'Bearer {AGNES_API_KEY}'})
                if poll.status_code >= 400:
                    TASKS[task_id] = {'status':'failed','error':f'Agnes status check {poll.status_code}: {poll.text[:500]}'}
                    return
                result = poll.json()
                status = str(result.get('status','')).lower()
                TASKS[task_id] = {'status':status or 'processing','progress':result.get('progress', min(95, 5+attempt)), 'video_id':video_id}
                if status == 'completed' and result.get('url'):
                    TASKS[task_id] = {'status':'completed','progress':100,'video_url':result['url']}
                    return
                if status == 'failed':
                    TASKS[task_id] = {'status':'failed','error':result.get('error') or 'Video generation failed'}
                    return
            TASKS[task_id] = {'status':'failed','error':'Generation timed out while waiting. Check Agnes dashboard; task may still be running.'}
    except Exception as exc:
        TASKS[task_id] = {'status':'failed','error':str(exc)[:700]}

@app.post('/api/generate')
async def generate(background_tasks: BackgroundTasks,
                   mode: str = Form('text'), prompt: str = Form(...),
                   aspect_ratio: str = Form('9:16'), duration: int = Form(6),
                   resolution: str = Form('720p'), image: Optional[UploadFile] = File(None)):
    if not AGNES_API_KEY:
        raise HTTPException(503, 'Backend admin has not configured AGNES_API_KEY.')
    prompt = prompt.strip()
    if not prompt:
        raise HTTPException(400, 'Please enter a video prompt.')
    if len(prompt) > 4000:
        raise HTTPException(400, 'Prompt is too long (maximum 4000 characters).')
    if mode not in ('text','image'):
        raise HTTPException(400, 'Unsupported generation mode.')
    image_data = None
    if mode == 'image':
        if image is None:
            raise HTTPException(400, 'Please upload a starting image.')
        raw = await image.read()
        if len(raw) > 10 * 1024 * 1024:
            raise HTTPException(413, 'Image must be 10 MB or smaller.')
        content_type = image.content_type or 'image/jpeg'
        if not content_type.startswith('image/'):
            raise HTTPException(400, 'Uploaded file must be an image.')
        image_data = f'data:{content_type};base64,' + base64.b64encode(raw).decode('ascii')
    task_id = uuid.uuid4().hex
    TASKS[task_id] = {'status':'queued','progress':0}
    background_tasks.add_task(run_video, task_id, prompt, mode, aspect_ratio, duration, resolution, image_data)
    return {'task_id':task_id, 'status':'queued', 'message':'Video generation queued.'}

@app.get('/api/status/{task_id}')
async def status(task_id: str):
    task = TASKS.get(task_id)
    if task is None:
        raise HTTPException(404, 'Task not found. It may have expired after a backend restart.')
    return task
