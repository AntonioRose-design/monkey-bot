#!/usr/bin/env node
/* Derive chapter coverage from current reader code and physically verified art.
   World galleries, covers and production briefs never become chapter sheets. */
'use strict';
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto'),vm=require('node:vm');
const ROOT=path.resolve(__dirname,'..'),ASSETS=path.join(ROOT,'app/src/main/assets');
const FILES={core:'app/src/main/assets/ant-meta-reader-core.js',expansion:'app/src/main/assets/ant-meta-comics-expansion-v1.js',reader:'app/src/main/assets/ant-meta-reader.js',zombie:'app/src/main/assets/ant-meta-r32-originals.js',zombieStoryboard:'docs/r32-zombie-storyboards.json',manifest:'app/src/main/assets/ant-meta-comic-asset-manifest.json',optionalManifest:'app/src/main/assets/ant-meta-r30-new-art-manifest.json',optionalRegistry:'app/src/main/assets/ant-meta-r30-art-registry.js',studios:'app/src/main/assets/ant-meta-studios-registry.json'};
const sha=data=>crypto.createHash('sha256').update(data).digest('hex');
const read=name=>fs.readFileSync(path.join(ROOT,FILES[name]),'utf8');
function generate(options={}){
 const errors=[],core=require(path.join(ROOT,FILES.core));require(path.join(ROOT,FILES.expansion)).apply(core);
 const reader=read('reader'),zombieSource=read('zombie'),match=zombieSource.match(/const chapters=(\[[\s\S]*?\]);/);
 if(!match)throw new Error('Cannot derive the Zombie runtime chapter catalog.');
 const zombieChapters=JSON.parse(match[1]),zombieStoryboard=JSON.parse(read('zombieStoryboard'));
 for(const chapter of zombieChapters){const entry=zombieStoryboard.chapters.find(row=>row.number===chapter.number);if(!entry||entry.title!==chapter.title||entry.story!==chapter.story)errors.push('Zombie runtime/storyboard mismatch at chapter '+chapter.number)}
 const catalog=core.stories.map(book=>({id:book.id,title:book.title,kind:'storybook',genre:book.genre,pages:book.pages}));
 catalog.push({id:'zombie',title:zombieStoryboard.title,kind:'short-text-preview',genre:'Fiction',pages:zombieChapters.map(chapter=>[chapter.title,chapter.story,'','',''])});
 const manifest=JSON.parse(read('manifest')),optional=JSON.parse(read('optionalManifest')),registry=options.registry||JSON.parse(read('studios'));
 const context={window:{}};vm.runInNewContext(read('optionalRegistry'),context,{timeout:1000});
 const imageBody=reader.match(/function chapterImagePath\(book,num\)\{([\s\S]*?)\}\s*\/\*/);
 if(!imageBody)throw new Error('Cannot inspect the actual reader artwork selector.');
 const imagePath=new Function('window','book','num',imageBody[1]);
 const seen=new Set();
 function verify(relative,expected){
  if(typeof relative!=='string'||relative.split('/').includes('..')||path.isAbsolute(relative)){errors.push('Unsafe artwork path '+relative);return null}
  const file=path.resolve(ASSETS,relative);if(!file.startsWith(ASSETS+path.sep)||!fs.existsSync(file)){errors.push('Missing chapter artwork '+relative);return null}
  if(!fs.realpathSync(file).startsWith(ASSETS+path.sep)){errors.push('Artwork symlink escapes bundled assets '+relative);return null}
  const data=fs.readFileSync(file),actual=sha(data);if(expected&&actual!==expected){errors.push('Artwork SHA mismatch '+relative);return null}
  return {path:relative,sha256:actual,bytes:data.length};
 }
 const books=catalog.map(book=>{
  const chapters=book.pages.map((page,index)=>{
   const number=index+1,selected=book.id==='zombie'?null:imagePath(context.window,book,index),protectedEntry=manifest.chapters?.[book.id]?.[String(number)],extra=optional.chapters?.[book.id]?.[String(number)];
   const assignments=registry.assets.filter(asset=>asset.contentAssignment?.seriesId===book.id&&asset.contentAssignment.chapterId==='chapter-'+String(number).padStart(2,'0'));
   const main=assignments.filter(asset=>asset.contentAssignment.pageId==='main');if(main.length>1)errors.push('Duplicate registered chapter '+book.id+' '+number);
   let illustration=null;
   if(selected){
    const entry=extra?.path===selected?extra:protectedEntry?.path===selected?protectedEntry:null,asset=main.find(row=>row.master.path==='app/src/main/assets/'+selected);
    if(!entry)errors.push('Runtime illustration lacks an integrity manifest: '+book.id+' '+number);
    if(protectedEntry&&protectedEntry.path===selected&&protectedEntry.title!==page[0])errors.push('Protected illustration title differs from actual reader: '+book.id+' '+number);
    const file=entry?verify(selected,entry.sha256):null;
    if(!asset)errors.push('Runtime chapter lacks a matching canonical asset record: '+book.id+' '+number);
    if(file&&asset&&asset.master.sha256!==file.sha256)errors.push('Canonical source SHA mismatch: '+book.id+' '+number);
    if(file&&asset&&asset.master.sha256===file.sha256){if(seen.has(file.sha256))errors.push('Same source reused as different chapters: '+book.id+' '+number);seen.add(file.sha256);illustration={...file,assetId:asset.id,titleMatched:!protectedEntry||protectedEntry.title===page[0]}}
   }else if(main.length)errors.push('Registered chapter is not wired to the current reader: '+book.id+' '+number);
   return {number,title:page[0],textEditionAvailable:typeof page[1]==='string'&&page[1].length>0,firstSheet:illustration?{status:'verified-illustrated',...illustration}:{status:'text-only',path:null,assetId:null},facingSheet:(()=>{const fp=book.id==='zombie'?null:context.window.AntMetaFacingArt?.[book.id]?.[String(number)];if(!fp)return{status:'not-registered',path:null};const fentry=optional.facing?.[book.id]?.[String(number)];const fasset=assignments.find(a=>a.contentAssignment.pageId==='right'&&a.master.path==='app/src/main/assets/'+fp);if(!fentry||fentry.path!==fp)errors.push('Facing illustration lacks integrity manifest: '+book.id+' '+number);if(!fasset)errors.push('Facing chapter lacks canonical asset record: '+book.id+' '+number);const ffile=fentry?verify(fp,fentry.sha256):null;if(ffile&&fasset&&fasset.master.sha256!==ffile.sha256)errors.push('Facing canonical SHA mismatch: '+book.id+' '+number);if(ffile&&seen.has(ffile.sha256))errors.push('Facing sheet reused: '+book.id+' '+number);if(ffile)seen.add(ffile.sha256);return ffile&&fasset?{status:'verified-illustrated',...ffile,assetId:fasset.id,titleMatched:true}:{status:'not-registered',path:null}})()};
  });
  const cover=book.id==='zombie'?zombieSource.match(/cover\.src='([^']+)'/)?.[1]:context.window.AntMetaR30Art.covers?.[book.id]||(['leafcutter','weaver','army','trapjaw','queen','fireant','desert','underground'].includes(book.id)?'assets/sequential/originals/'+book.id+'/hero.webp':null);
  const coverFile=cover?verify(cover):null,illustrated=chapters.filter(chapter=>chapter.firstSheet.status==='verified-illustrated').length;
  return {seriesId:book.id,title:book.title,kind:book.kind,genre:book.genre,writtenChapters:chapters.length,verifiedIllustratedFirstSheets:illustrated,textOnlyFirstSheets:chapters.length-illustrated,verifiedFacingSheets:chapters.filter(chapter=>chapter.facingSheet.status==='verified-illustrated').length,cover:coverFile?{status:'physically-present',...coverFile}:{status:'unavailable',path:cover||null},chapters};
 });
 const sourceHashes=Object.fromEntries(Object.entries(FILES).map(([key,file])=>[key,{path:file,sha256:sha(fs.readFileSync(path.join(ROOT,file)))}]));
 const chapters=books.reduce((sum,book)=>sum+book.writtenChapters,0),illustrated=books.reduce((sum,book)=>sum+book.verifiedIllustratedFirstSheets,0);
 const coverage={schemaVersion:1,scope:'Current reader catalog and physically verified chapter artwork. Covers, fictional world galleries and plans are excluded from illustrated-chapter totals.',sources:sourceHashes,valid:errors.length===0,errors,totals:{books:books.length,writtenChapters:chapters,verifiedIllustratedFirstSheets:illustrated,textOnlyFirstSheets:chapters-illustrated,verifiedFacingSheets:books.reduce((sum,book)=>sum+book.verifiedFacingSheets,0)},books};
 const selected=core.stories.filter(book=>['jungle','polar','island','legends'].includes(book.id));
 const sourceReport={schemaVersion:1,scope:'Source-derived repository chapter titles and scenes; not a reconciliation claim about an unavailable incoming archive.',source:sourceHashes.expansion,books:selected.map(book=>({seriesId:book.id,title:book.title,genre:book.genre,framing:book.id==='polar'?'Northern boreal woodland seasonal ecology; permanent arctic glacier scenes are not documentary chapter evidence.':book.id==='island'?'Introduced ants and island ecosystem impacts; not a conquest endorsement.':book.id==='legends'?'Explicitly fictional.':'Rainforest predator/prey narrative from current reader.',chapters:book.pages.map((page,index)=>({number:index+1,title:page[0],scene:page[1],dialogueRole:page[2],dialogue:page[3],scienceNote:page[4],verifiedFirstSheet:books.find(row=>row.seriesId===book.id).chapters[index].firstSheet.status==='verified-illustrated'}))}))};
 sourceReport.totals={books:sourceReport.books.length,chapters:sourceReport.books.reduce((sum,book)=>sum+book.chapters.length,0)};
 return {coverage,sourceReport};
}
const OUTPUTS={coverage:'docs/artwork/chapter-coverage-r35.json',sourceReport:'docs/artwork/four-book-80-chapter-source-report-r35.json'};
function main(){const result=generate(),check=process.argv.includes('--check');for(const [key,file] of Object.entries(OUTPUTS)){const output=JSON.stringify(result[key],null,2)+'\n',target=path.join(ROOT,file);if(check){if(!fs.existsSync(target)||fs.readFileSync(target,'utf8')!==output)throw new Error('Coverage report is stale: '+file)}else{fs.mkdirSync(path.dirname(target),{recursive:true});fs.writeFileSync(target,output)}}console.log('Chapter coverage: '+JSON.stringify(result.coverage.totals)+'; four-book source report '+result.sourceReport.totals.chapters+' chapters.');if(!result.coverage.valid){for(const error of result.coverage.errors)console.error(error);process.exitCode=1}}
if(require.main===module)try{main()}catch(error){console.error(error.message);process.exitCode=1}
module.exports={generate,OUTPUTS};
