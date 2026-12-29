"""Inert, create-only laptop file staging. Never import or acquire on upload."""
import base64, hashlib, os, re, tempfile, uuid
import copy, fcntl, json
from pathlib import Path
import nfl_refresh as original
from zipfile import ZipFile, BadZipFile
from io import BytesIO
import nfl_excel_import as excel
import nfl_forecast_import as source
from nfl_activity import REQUIRED
from nfl_accounting import PNL_FIELDS, rows
from performance_reader import safe_path

MAX_BODY = 12 * 1024 * 1024


def stage(workflow, state_root, payload):
    if not isinstance(payload,dict) or set(payload)!={'name','kind','data'}:
        raise ValueError('Upload requires one filename, file kind and encoded file')
    name,kind,encoded=(payload[k] for k in ('name','kind','data'))
    if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._()-]{0,95}',name) or '..' in name:
        raise ValueError('Use a simple filename without folders or hidden-file prefixes')
    if kind not in ('forecast','activity','pnl') or not isinstance(encoded,str):raise ValueError('Choose workbook, All Activity or realized P&L')
    suffix=Path(name).suffix.lower()
    if suffix != ('.xlsx' if kind=='forecast' else '.csv'):raise ValueError('File extension does not match its selected kind')
    if len(encoded)>((excel.MAX_BYTES+2)//3)*4:raise ValueError('File must be at most 8 MiB')
    try:raw=base64.b64decode(encoded,validate=True)
    except (ValueError,TypeError) as exc:raise ValueError('Invalid encoded file') from exc
    if not 0<len(raw)<=excel.MAX_BYTES:raise ValueError('File must be nonempty and at most 8 MiB')
    publication=None
    if kind=='forecast':
        try:
            archive = ZipFile(BytesIO(raw))
        except BadZipFile as exc:
            raise ValueError('Invalid workbook') from exc
        with archive:
            if any('vba' in n.lower() or n.lower().endswith('.bin') for n in archive.namelist()):raise ValueError('Macro-enabled workbooks are not accepted')
        # No file-time fallback: upload time is not a publication timestamp.
        parsed=excel.parse(raw)
        publication=parsed['updated_at']
        if source.timestamp(publication)>source.timestamp(source.now()):raise ValueError('Forecast publication time is in the future')
    else:
        rows(raw,REQUIRED if kind=='activity' else PNL_FIELDS)
    digest=hashlib.sha256(raw).hexdigest()
    target=safe_path(workflow.inbox,'upload-'+digest+'-'+name)
    receipt=safe_path(state_root, 'uploads/'+digest+'-'+kind+'-'+uuid.uuid4().hex+'.json')
    record={'sha256':digest,'kind':kind,'original_name':name,'staged_name':target.name,'staged_at':source.now(),'published_at':publication,'scope':'inbox staging only; no import, providers or reports'}
    if target.exists():
        if target.read_bytes()!=raw:raise ValueError('Existing staged file differs; refusing overwrite')
    else:
        with tempfile.NamedTemporaryFile(dir=workflow.inbox,prefix='.upload-',suffix='.part',delete=False) as out:
            temporary=Path(out.name)
            try:
                out.write(raw);out.flush();os.fsync(out.fileno())
            except Exception:
                temporary.unlink(missing_ok=True);raise
        try:
            try:os.link(temporary,target)
            except FileExistsError:
                if target.is_symlink() or target.read_bytes()!=raw:raise ValueError('Upload destination changed; refusing overwrite')
        finally:temporary.unlink(missing_ok=True)
    # Multiple explicit upload receipts are append-only; identical upload is idempotent in the inbox.
    source.write_once(receipt,source.encode(record))
    item=next(f for f in workflow.catalog()['files'] if f['name']==target.name)
    return {'state':'staged','kind':kind,'file':item,'published_at':publication,'message':'File added to the mini inbox. Select the required files, then click Refresh Bet Sheet or Update accounting. No import has run.'}


class Workflow(original.Workflow):
    def __init__(self,root,comparison_store,inbox=None):
        super().__init__(root,inbox,comparison_store=comparison_store)
        self.comparison_store=Path(comparison_store);self._writer_handle=None
        # Select by embedded capture chronology, independent of transfer times.
        from nfl_predictions import folders
        self.boards = {}
        for folder in folders(self.data):
            record = json.loads((folder/'comparison.json').read_bytes())
            self.boards[f"{record['season']}-{record['week']}"] = folder
        attempts=list((self.data/'refreshes').glob('*/started.json'))
        if attempts:
            latest=max(attempts,key=lambda p:source.timestamp(json.loads(safe_path(self.data, str(p.relative_to(self.data))).read_bytes())['at'])).parent
            if not any((latest/name).exists() for name in ('complete.json','partial.json','failed.json')):
                self.status={'state':'attention','message':'Previous NFL refresh did not record completion. Saved evidence and prior sheets are retained; inspect before explicitly retrying.'}

    def writer(self):
        path=safe_path(self.comparison_store,'refresh.lock')
        handle=path.open('a+b')
        try:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except Exception:
            handle.close();raise ValueError('Another NFL refresh or accounting update is running')
        return handle

    def generate(self,payload,automatic_inputs=None):
        if not isinstance(payload,dict) or set(payload)-{'forecast','activity','performance_week','retry_missing'}:raise ValueError('Select workbook and activity files; unsupported parameters are not accepted')
        handle=self.writer();self._writer_handle=handle
        try:return super().generate(payload,automatic_inputs=automatic_inputs)
        except Exception:
            self._writer_handle=None;handle.close();raise

    def run(self,*args,**kwargs):
        handle=self._writer_handle
        try:
            result = super().run(*args,**kwargs)
            complete = self.status.get('state') == 'complete'
        finally:
            self._writer_handle=None
            if handle is not None:handle.close()
        preload = getattr(self, 'preload', None)
        if complete and preload is not None:
            preload.request('NFL refresh')
        return result

    def update_accounting(self,payload):
        if not isinstance(payload,dict) or set(payload)!={'activity','pnl'}:raise ValueError('Select All Activity and realized P&L files')
        with self.writer():return super().update_accounting(payload)

    def file_bytes(self,spec,kind,with_time=False):
        path=self.files.get(spec.get('id')) if isinstance(spec,dict) else None
        if kind=='.xlsx' and path is not None and path.name.startswith('upload-'):
            value=super().file_bytes(spec,kind,False)
            parsed=excel.parse(value[0])  # No filesystem-time fallback for browser uploads.
            if source.timestamp(parsed['updated_at'])>source.timestamp(source.now()):raise ValueError('Forecast publication time is in the future')
            return (*value,None) if with_time else value
        return super().file_bytes(spec,kind,with_time)

def stage_legacy(workflow,state_root,payload):
    # Keep old endpoint create-only and local. It never changes automatic iCloud selection.
    legacy=copy.copy(workflow)
    legacy.inbox = safe_path(workflow.root, 'Downloads/NFL')
    if legacy.inbox.resolve() == workflow.inbox or not legacy.inbox.is_dir():
        raise ValueError('A separate local upload directory is required')
    result=stage(legacy,state_root,payload)
    result['message']='File staged in the legacy local inbox only; automatic input selection is unchanged. No import has run.'
    return result
