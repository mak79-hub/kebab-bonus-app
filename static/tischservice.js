document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('kassieren');
    if (form) {
        const choices = [...form.querySelectorAll('input[name=gast]:enabled')];
        function update() {
            const total = choices.filter(x => x.checked).reduce((sum, x) => sum + Number(x.dataset.cent), 0);
            const output = document.getElementById('summe');
            if (output) output.textContent = (total / 100).toLocaleString('de-DE', {style:'currency',currency:'EUR'});
            form.querySelectorAll('button[name=art]').forEach(button => button.disabled = !choices.some(x => x.checked));
        }
        form.addEventListener('change', update);
        document.getElementById('alle')?.addEventListener('click', () => {
            const select = choices.some(x => !x.checked);
            choices.forEach(x => x.checked = select);
            update();
        });
        update();
    }
    const scan = document.getElementById('scan');
    const video = document.getElementById('kamera');
    let stream;
    let requesting = false;
    function stop() {
        stream?.getTracks().forEach(track => track.stop());
        stream = null;
        if (video) {video.srcObject = null; video.hidden = true;}
        if (scan) scan.textContent = 'Tisch-QR scannen';
    }
    window.addEventListener('pagehide', stop);
    scan?.addEventListener('click', async () => {
        if (stream) {stop(); return;}
        if (requesting) return;
        requesting = true;
        const message = document.getElementById('scanmeldung');
        try {
            stream = await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'}},audio:false});
            video.srcObject = stream;
            video.hidden = false;
            await video.play();
            scan.textContent = 'Kamera schließen';
            message.textContent = 'Tisch-QR-Code vor die Kamera halten.';
            const canvas = document.createElement('canvas');
            const ctx = canvas.getContext('2d',{willReadFrequently:true});
            function read() {
                if (!stream) return;
                if (video.readyState >= 2 && video.videoWidth) {
                    canvas.width = Math.min(640,video.videoWidth);
                    canvas.height = Math.round(canvas.width * video.videoHeight / video.videoWidth);
                    ctx.drawImage(video,0,0,canvas.width,canvas.height);
                    const img = ctx.getImageData(0,0,canvas.width,canvas.height);
                    const code = jsQR(img.data,img.width,img.height);
                    if (code) {
                        let url;
                        try {url=new URL(code.data);} catch {}
                        if (url && url.origin===location.origin && /^\/tisch(?:\/\d+)?$/.test(url.pathname)) {
                            stop(); location.assign(url.pathname === '/tisch' ? '/kellner?eingabe=1' : url.pathname.replace('/tisch/','/kellner/')); return;
                        }
                        message.textContent='Bitte einen Tischcode dieses Restaurants scannen.';
                    }
                }
                setTimeout(read,180);
            }
            read();
        } catch {
            stop();
            message.textContent='Bitte die Tischnummer eingeben oder den Code mit der Handykamera öffnen.';
        } finally {requesting=false;}
    });
    if (location.search==='?eingabe=1') document.querySelector('input[name=nr]')?.focus();
    if (document.querySelector('[data-aktuell]')) {
        // Keep the selection and scanner stable while staff work on a table.
        setInterval(() => {
            if (document.hidden || stream || requesting || document.querySelector('input:checked') ||
                document.activeElement?.matches('input,button,select,a') || document.querySelector('input[name=nr]')?.value) return;
            location.reload();
        },12000);
    }
});

document.addEventListener('DOMContentLoaded', () => {
    const queue = document.getElementById('kuechenbons');
    if (!queue) return;
    const message = document.getElementById('kuechenstatus');
    async function aktualisieren() {
        try {
            if (document.hidden) return;
            const response = await fetch(location.href,{cache:'no-store'});
            if (response.redirected) {location.assign(response.url); return;}
            if (!response.ok) throw new Error();
            const page = new DOMParser().parseFromString(await response.text(),'text/html');
            const neu = page.getElementById('kuechenbons');
            if (!neu) throw new Error();
            if (queue.innerHTML !== neu.innerHTML) queue.replaceChildren(...neu.children);
            message.textContent = '';
        } catch {
            message.textContent = 'Verbindung unterbrochen. Die zuletzt geladenen Bons bleiben sichtbar.';
        } finally {setTimeout(aktualisieren,4000);}
    }
    setTimeout(aktualisieren,4000);
});
