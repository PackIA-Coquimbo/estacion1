"""Human review, grouped dataset export, training and independent test evaluation."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
from PIL import Image
from .client_e2 import _atomic_bytes
from .desenfoque_movimiento import DEFAULT_ANGLES, DEFAULT_LENGTHS, augment_training_split
from .metricas_deteccion import (DEFAULT_THRESHOLDS, best_threshold, format_table,
                                 sweep)

# `base` reproduce el entrenamiento validado hasta ahora. `generalizar` está
# pensado para el salto de dominio que viene: el modelo actual se entrenó con
# naranjas artificiales pintadas y debe reconocer fruta distinta en movimiento.
# Un aumento más fuerte reduce el sobreajuste al color y al montaje concretos.
PRESETS = {
    'base': {
        'epochs': 60, 'batch': 2, 'imgsz': 640, 'patience': 15, 'freeze': 10,
        'optimizer': 'AdamW', 'lr0': 0.0005, 'cos_lr': False,
        'degrees': 180.0, 'flipud': 0.5, 'fliplr': 0.5,
        'hsv_h': 0.12, 'hsv_s': 0.7, 'hsv_v': 0.5,
        'scale': 0.5, 'translate': 0.15, 'shear': 0.0, 'perspective': 0.0,
        'mosaic': 0.3, 'mixup': 0.0, 'cutmix': 0.0, 'multi_scale': 0.0,
        'close_mosaic': 15, 'erasing': 0.0,
    },
    'generalizar': {
        'epochs': 120, 'batch': 2, 'imgsz': 640, 'patience': 30, 'freeze': 10,
        'optimizer': 'AdamW', 'lr0': 0.0005, 'cos_lr': True,
        'degrees': 180.0, 'flipud': 0.5, 'fliplr': 0.5,
        # Tono y saturación amplios: la fruta real no tiene el color de las
        # naranjas pintadas, y una naranja verde o deteriorada tampoco.
        'hsv_h': 0.20, 'hsv_s': 0.9, 'hsv_v': 0.6,
        # Escala, traslación y perspectiva amplias: distinta distancia, altura y
        # ángulo de cámara a los del montaje de recolección.
        'scale': 0.6, 'translate': 0.20, 'shear': 5.0, 'perspective': 0.0005,
        'mosaic': 0.6, 'mixup': 0.15, 'cutmix': 0.15, 'multi_scale': 0.5,
        'close_mosaic': 20, 'erasing': 0.0,
    },
}

# Argumentos que se pueden fijar desde el CLI y sobrescriben el preset.
TUNABLE = tuple(PRESETS['base'])


def records(raw):
    for path in sorted(Path(raw).glob('*.json')):
        record=json.loads(path.read_text(encoding='utf-8'))
        if 'image' in record and 'fruit_group' in record:
            yield path,record


def review(raw, force=False):
    import cv2
    for path,record in records(raw):
        if record.get('training_exclusion'):
            print(f'Excluida por identidad/revisión pendiente: {path.name}')
            continue
        if record.get('reviewed') and not force: continue
        frame=cv2.imread(str(path.parent/record['image']))
        if frame is None: raise ValueError(f'No se pudo leer {record["image"]}')
        title='Etiquetar: ENTER/SPACE confirma cuadro; ESC termina seleccion'
        # Scale only the GUI; annotation coordinates are stored at original size.
        scale=min(1,1000/frame.shape[1],700/frame.shape[0])
        preview=cv2.resize(frame,(round(frame.shape[1]*scale),round(frame.shape[0]*scale)))
        print(f'{record["fruit_group"]} {record["camera"]}: dibuja TODAS las naranjas visibles')
        selected=cv2.selectROIs(title,preview,showCrosshair=True,fromCenter=False)
        cv2.destroyAllWindows()
        if len(selected):
            answer=input('S: guardar cuadros / Q: salir / Enter: omitir: ').strip().lower()
            if answer=='q': return
            if answer!='s': continue
            width,height=frame.shape[1],frame.shape[0]
            record['boxes']=[[max(0,round(x/scale)),max(0,round(y/scale)),
                              min(width,round((x+w)/scale)),min(height,round((y+h)/scale))]
                             for x,y,w,h in selected if w>0 and h>0]
        else:
            answer=input('E: confirmar que NO hay naranjas / Q: salir / Enter: omitir: ').strip().lower()
            if answer=='q': return
            if answer!='e': continue
            record['boxes']=[]
        record['reviewed']=True
        _atomic_bytes(path,json.dumps(record,ensure_ascii=False,indent=2).encode('utf-8'))


def export_dataset(raw, destination):
    raw,destination=Path(raw),Path(destination)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError('Usa una carpeta de dataset nueva para cada versión')
    samples=[(p,r) for p,r in records(raw) if r.get('reviewed') and isinstance(r.get('boxes'),list)
             and not r.get('training_exclusion')]
    groups=sorted({r['fruit_group'] for _,r in samples},
                  key=lambda g:hashlib.sha256(g.encode()).hexdigest())
    positive_groups=sorted({r['fruit_group'] for _,r in samples if r['boxes']},
                           key=lambda g:hashlib.sha256(g.encode()).hexdigest())
    if len(positive_groups)<3:
        raise ValueError('Se necesitan al menos tres frutas físicas etiquetadas; eso solo permite probar el flujo, no demostrar precisión')
    split_path=raw/'group_splits.json'
    splits=json.loads(split_path.read_text(encoding='utf-8')) if split_path.exists() else {}
    if not splits:
        count=len(positive_groups); validation=max(1,round(count*.15)); test=max(1,round(count*.15))
        splits={g:('val' if i<validation else 'test' if i<validation+test else 'train')
                for i,g in enumerate(positive_groups)}
    for group in groups:
        if group not in splits:
            bucket=int(hashlib.sha256(group.encode()).hexdigest(),16)%100
            splits[group]='train' if bucket<70 else 'val' if bucket<85 else 'test'
    if {splits[g] for g in positive_groups}!={'train','val','test'}:
        raise ValueError('Faltan frutas positivas revisadas en alguno de los conjuntos persistidos')
    prepared=[]
    positives={split:0 for split in ('train','val','test')}
    for path,record in samples:
        image_path=path.parent/Path(record['image']).name
        with Image.open(image_path) as image: width,height=image.size
        lines=[]
        for x1,y1,x2,y2 in record['boxes']:
            if not (0<=x1<x2<=width and 0<=y1<y2<=height):
                raise ValueError(f'Cuadro inválido: {path}')
            lines.append(f'0 {(x1+x2)/2/width:.6f} {(y1+y2)/2/height:.6f} {(x2-x1)/width:.6f} {(y2-y1)/height:.6f}')
        split=splits[record['fruit_group']]
        positives[split]+=len(lines)
        prepared.append((path,record,image_path,split,lines))
    if any(v==0 for v in positives.values()):
        raise ValueError('Cada conjunto debe tener al menos una naranja anotada; añade más frutas')
    for path,record,image_path,split,lines in prepared:
        folder=destination/'images'/split; labels=destination/'labels'/split
        folder.mkdir(parents=True,exist_ok=True); labels.mkdir(parents=True,exist_ok=True)
        shutil.copy2(image_path,folder/image_path.name)
        (labels/(image_path.stem+'.txt')).write_text('\n'.join(lines),encoding='utf-8')
    config={'path':destination.resolve().as_posix(),'train':'images/train',
            'val':'images/val','test':'images/test','names':{0:'orange'}}
    _atomic_bytes(destination/'data.yaml',json.dumps(config,indent=2).encode('utf-8'))
    _atomic_bytes(destination/'provenance.json',json.dumps(
        [{'image':r['image'],'fruit_group':r['fruit_group'],'camera':r['camera'],'split':s}
         for _,r,_,s,_ in prepared],indent=2).encode('utf-8'))
    _atomic_bytes(split_path,json.dumps(splits,indent=2).encode('utf-8'))
    return destination/'data.yaml'


def resolve_hyperparameters(args) -> dict:
    """Combina el preset con los valores fijados explícitamente en el CLI."""
    if args.preset not in PRESETS:
        raise ValueError(f'Preset desconocido: {args.preset}')
    values = dict(PRESETS[args.preset])
    for name in TUNABLE:
        given = getattr(args, name, None)
        if given is not None:
            values[name] = given
    return values


def dataset_split_folders(data_path: Path, split: str) -> tuple[Path, Path]:
    """Carpetas de imágenes y anotaciones de un conjunto del dataset exportado."""
    config = json.loads(Path(data_path).read_text(encoding='utf-8'))
    if split not in config:
        raise ValueError(f'El dataset no define el conjunto {split}')
    root = Path(config['path'])
    relative = str(config[split])
    images = root / relative
    # La ruta relativa es 'images/<split>'; solo se sustituye ahí, no en `path`,
    # que podría contener la palabra 'images' en una carpeta del usuario.
    labels = root / (relative.replace('images', 'labels', 1)
                     if 'images' in relative else f'labels/{split}')
    if not images.is_dir():
        raise ValueError(f'Falta la carpeta de imágenes {images}')
    if not labels.is_dir():
        raise ValueError(f'Falta la carpeta de anotaciones {labels}')
    return images, labels


def read_truth_boxes(label_path: Path, width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Convierte anotaciones YOLO normalizadas a cajas en píxeles."""
    boxes = []
    if not label_path.is_file():
        return boxes
    for line in label_path.read_text(encoding='utf-8').splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        center_x, center_y, box_width, box_height = (float(value) for value in parts[1:5])
        boxes.append((round((center_x - box_width / 2) * width),
                      round((center_y - box_height / 2) * height),
                      round((center_x + box_width / 2) * width),
                      round((center_y + box_height / 2) * height)))
    return boxes


def collect_predictions(model, images_dir: Path, labels_dir: Path,
                        device='cpu', imgsz=640, floor=0.05) -> list:
    """Predice una vez por foto a confianza baja, para barrer umbrales después."""
    samples = []
    for image_path in sorted(path for path in images_dir.iterdir() if path.is_file()):
        with Image.open(image_path) as opened:
            width, height = opened.size
        truth = read_truth_boxes(labels_dir / (image_path.stem + '.txt'), width, height)
        result = model.predict(str(image_path), conf=floor, imgsz=imgsz,
                               device=device, verbose=False)[0]
        predictions = []
        for row in result.boxes.data.cpu().numpy():
            x1, y1, x2, y2, confidence = row[:5]
            predictions.append(((float(x1), float(y1), float(x2), float(y2)),
                                float(confidence)))
        samples.append((truth, predictions))
    return samples


def _float_list(text: str) -> tuple[float, ...]:
    values = tuple(float(part) for part in str(text).split(',') if part.strip())
    if not values:
        raise ValueError('Se requiere al menos un valor')
    return values


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    label=sub.add_parser('label'); label.add_argument('--raw',type=Path,default=Path('dataset_naranjas/raw'))
    label.add_argument('--review-all', action='store_true', help='Revisar también recuadros ya confirmados')
    export=sub.add_parser('export'); export.add_argument('--raw',type=Path,default=Path('dataset_naranjas/raw'))
    export.add_argument('--destination',type=Path,required=True)
    export.add_argument('--desenfoque-movimiento',action='store_true',
                        help='Agregar copias arrastradas al conjunto de entrenamiento, '
                             'para tolerar fruta en movimiento sobre la cinta')
    export.add_argument('--arrastre-largos',type=_float_list,
                        default=DEFAULT_LENGTHS,
                        help='Largos del arrastre en píxeles, separados por coma (ej. 9,15)')
    export.add_argument('--arrastre-angulos',type=_float_list,
                        default=DEFAULT_ANGLES,
                        help='Ángulos del arrastre en grados (0 = horizontal, el de una cinta de frente)')
    for command in ('train','evaluate'):
        task=sub.add_parser(command); task.add_argument('--data',type=Path,required=True)
        task.add_argument('--model',type=Path,required=True)
        task.add_argument('--device',default='cpu')
        if command=='train':
            task.add_argument('--preset',choices=tuple(PRESETS),default='base',
                              help="'base' reproduce el entrenamiento validado; 'generalizar' "
                                   'usa aumento más fuerte para fruta y montaje distintos')
            # Sin valor explícito manda el preset, que conserva los valores
            # conservadores para CPU de 8 GB elegidos en la revisión del 4-dic.
            task.add_argument('--epochs',type=int,default=None)
            task.add_argument('--batch',type=int,default=None,help='Lote; el preset usa 2 para CPU de 8 GB')
            task.add_argument('--imgsz',type=int,default=None)
            task.add_argument('--patience',type=int,default=None)
            task.add_argument('--freeze',type=int,default=None,
                              help='Capas congeladas. 10 conserva los rasgos generales de COCO')
            task.add_argument('--workers',type=int,default=0)
            task.add_argument('--horas',type=float,default=None,
                              help='Límite de horas de entrenamiento; útil en CPU, donde '
                                   "'generalizar' con 120 épocas puede tardar mucho")
            task.add_argument('--optimizer',default=None)
            task.add_argument('--lr0',type=float,default=None)
            task.add_argument('--cos-lr',dest='cos_lr',action='store_true',default=None)
            task.add_argument('--degrees',type=float,default=None,
                              help='Rotación aleatoria en grados (±degrees) para tolerar cámaras inclinadas')
            task.add_argument('--flipud',type=float,default=None)
            task.add_argument('--fliplr',type=float,default=None)
            task.add_argument('--hsv-h',type=float,default=None,
                              help='Variación de tono para tolerar naranjas pintadas de distintos colores/estados')
            task.add_argument('--hsv-s',type=float,default=None)
            task.add_argument('--hsv-v',type=float,default=None)
            task.add_argument('--scale',type=float,default=None)
            task.add_argument('--translate',type=float,default=None)
            task.add_argument('--shear',type=float,default=None)
            task.add_argument('--perspective',type=float,default=None)
            task.add_argument('--mosaic',type=float,default=None)
            task.add_argument('--mixup',type=float,default=None)
            task.add_argument('--cutmix',type=float,default=None)
            task.add_argument('--multi-scale',dest='multi_scale',type=float,default=None)
            task.add_argument('--close-mosaic',dest='close_mosaic',type=int,default=None)
            task.add_argument('--erasing',type=float,default=None)
            task.add_argument('--project',type=Path,default=Path('runs/naranjas'))
        else:
            task.add_argument('--barrido',action='store_true',
                              help='Barrer el umbral de confianza sobre el conjunto de prueba '
                                   'y proponer el punto de operación')
            task.add_argument('--umbrales',type=_float_list,default=DEFAULT_THRESHOLDS,
                              help='Umbrales a comparar, separados por coma')
            task.add_argument('--min-recall',dest='min_recall',type=float,default=None,
                              help='Recall mínimo exigido; entre los umbrales que lo cumplen '
                                   'se elige el de mayor precisión')
            task.add_argument('--split',default='test',
                              help="Conjunto a evaluar ('test' por defecto; no uses 'train')")
            task.add_argument('--imgsz',type=int,default=640)
            task.add_argument('--informe',type=Path,default=None,
                              help='Guardar el barrido como JSON para registrar el punto de operación')
    args=parser.parse_args()
    if args.command=='label': review(args.raw, force=args.review_all)
    elif args.command=='export':
        data_yaml=export_dataset(args.raw,args.destination)
        print(data_yaml)
        if args.desenfoque_movimiento:
            images,labels=dataset_split_folders(data_yaml,'train')
            created=augment_training_split(
                images,labels,
                lengths=tuple(int(round(value)) for value in args.arrastre_largos),
                angles=tuple(args.arrastre_angulos))
            print(f'Desenfoque de movimiento: {len(created)} imágenes agregadas a entrenamiento '
                  '(validación y prueba quedan sin alterar)')
    else:
        if not args.model.is_file() or not args.data.is_file():
            raise ValueError('Se requiere modelo y dataset locales existentes')
        from ultralytics import YOLO
        model=YOLO(str(args.model))
        if args.command=='train':
            values=resolve_hyperparameters(args)
            # La validación de rangos se hace sobre los valores ya resueltos,
            # porque sin opción explícita los argumentos llegan en None.
            if (min(values['batch'],values['imgsz'],values['epochs']) < 1
                    or min(values['patience'],values['freeze'],args.workers) < 0
                    or (args.horas is not None and args.horas <= 0)):
                raise ValueError('Parámetros de entrenamiento fuera de rango')
            if args.horas is not None:
                values['time']=args.horas
            print(f'Preset {args.preset}: '+', '.join(f'{k}={v}' for k,v in sorted(values.items())))
            model.train(data=str(args.data),device=args.device,
                        project=str(args.project.resolve()),name='detector',
                        seed=42,workers=args.workers,**values)
        elif getattr(args,'barrido',False):
            if args.split=='train':
                raise ValueError('El barrido sobre el conjunto de entrenamiento no mide generalización')
            images,labels=dataset_split_folders(args.data,args.split)
            samples=collect_predictions(model,images,labels,args.device,args.imgsz)
            scores=sweep(samples,args.umbrales)
            print(format_table(scores))
            chosen=best_threshold(scores,args.min_recall)
            print(f'\nUmbral propuesto: {chosen.threshold:.2f} '
                  f'(precision {chosen.precision:.3f}, recall {chosen.recall:.3f}, '
                  f'F1 {chosen.f1:.3f}, {chosen.images_without_detection} de {chosen.images} '
                  'fotos sin detección)')
            print('Pasa este valor como --yolo-confidence. Un barrido sobre pocas frutas no '
                  'demuestra precisión: revísalo con naranjas nuevas sobre la cinta.')
            if args.informe:
                _atomic_bytes(args.informe,json.dumps(
                    {'conjunto':args.split,'modelo':str(args.model),
                     'umbral_propuesto':chosen.threshold,
                     'resultados':[score.as_dict() for score in scores]},
                    ensure_ascii=False,indent=2).encode('utf-8'))
                print(f'Informe guardado en {args.informe}')
        else:
            model.val(data=str(args.data),split=args.split,device=args.device,imgsz=args.imgsz)


if __name__=='__main__': main()
