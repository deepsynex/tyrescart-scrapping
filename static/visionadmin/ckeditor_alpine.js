/*
 * Keep Alpine.js markup intact in CKEditor 4 (pages, sections, blogs).
 *
 * CKEditor's HTML parser only reads attribute names made of letters, digits, "-", ":" and ".".
 * At an Alpine shorthand such as @click="..." it stops reading the tag, so that attribute and
 * EVERY attribute after it on the same tag are lost (a FAQ <button type="button" @click="..."
 * class="..."> was saved as a bare <button type="button">). allowedContent = true does not help:
 * the attributes are gone before the content filter runs.
 *
 * Fix: before CKEditor parses any HTML (setData, paste, switching back from Source), rewrite
 * @event to Alpine's long form x-on:event, which the parser reads and Alpine treats the same.
 * Also drop bis_skin_checked="1", which the Bitdefender browser extension adds to copied HTML.
 *
 * CKEditor also deletes empty inline elements by default, so an empty <span> used as a coloured
 * dot or an icon (<span class="h-1.5 w-1.5 rounded-full bg-emerald-400"></span>) vanished on
 * every save. Empty <span> and <i> are kept.
 * Call window.tvHookCkeditorAlpine() before CKEDITOR.replace(...).
 */
(function () {
  // One @attribute inside a tag: "<button type="button" @click.prevent=" -> "... x-on:click.prevent="
  var AT_ATTR = /(<[a-zA-Z][^<>]*?\s)@([a-zA-Z][\w.:-]*)(?=[\s=\/>])/g;

  function fixAlpineHtml(html) {
    if (typeof html !== 'string' || html.indexOf('@') === -1 && html.indexOf('bis_skin_checked') === -1) return html;
    var prev;
    do { prev = html; html = html.replace(AT_ATTR, '$1x-on:$2'); } while (html !== prev);
    return html.replace(/\s+bis_skin_checked="1"/g, '');
  }

  function hook() {
    if (!window.CKEDITOR) return false;
    if (window.CKEDITOR.__tvAlpineHooked) return true;
    window.CKEDITOR.__tvAlpineHooked = true;
    if (window.CKEDITOR.dtd && window.CKEDITOR.dtd.$removeEmpty) {
      window.CKEDITOR.dtd.$removeEmpty.span = 0;  // keep empty <span> (dots, icons)
      window.CKEDITOR.dtd.$removeEmpty.i = 0;     // keep empty <i> (icon fonts)
    }
    window.CKEDITOR.on('instanceCreated', function (evt) {
      var editor = evt.editor;
      // Priority 1: dataValue is still the raw HTML string, before the parser sees it.
      editor.on('toHtml', function (e) {
        if (e.data && typeof e.data.dataValue === 'string') e.data.dataValue = fixAlpineHtml(e.data.dataValue);
      }, null, null, 1);
      editor.on('paste', function (e) {
        if (e.data && typeof e.data.dataValue === 'string') e.data.dataValue = fixAlpineHtml(e.data.dataValue);
      }, null, null, 1);
    });
    return true;
  }

  window.tvFixAlpineHtml = fixAlpineHtml;
  window.tvHookCkeditorAlpine = hook;

  if (!hook()) {
    var tries = 0;
    var t = setInterval(function () { if (hook() || ++tries > 400) clearInterval(t); }, 25);
  }
})();
