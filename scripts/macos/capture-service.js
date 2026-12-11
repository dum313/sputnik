// Служба принимает только тот pasteboard, который macOS прислала для этого вызова.
ObjC.import("AppKit");

const serviceName = "Сохранить в Спутник";
const cocoa = value => value && !value.isNil() ? ObjC.unwrap(value) : "";

function selectedContent(board) {
  let selection = cocoa(board.stringForType($.NSPasteboardTypeString));
  let url = cocoa(board.stringForType($.NSPasteboardTypeURL));
  // WebArchive может содержать адрес исходной страницы вместе с выделением.
  if (!url) {
    const data = board.dataForType("Apple Web Archive pasteboard type");
    if (data && !data.isNil() && Number(data.length) <= 4 * 1024 * 1024) {
      const archive = $.NSPropertyListSerialization.propertyListWithDataOptionsFormatError(data, 0, null, null);
      if (archive && !archive.isNil()) {
        const main = archive.objectForKey("WebMainResource");
        if (main && !main.isNil()) url = cocoa(main.objectForKey("WebResourceURL"));
      }
    }
  }
  if (!url) {
    const origins = ObjC.deepUnwrap(board.propertyListForType("WebURLsWithTitlesPboardType"));
    if (Array.isArray(origins) && Array.isArray(origins[0])) url = origins[0][0] || "";
  }
  if (!selection) {
    const rich = board.dataForType($.NSPasteboardTypeRTF);
    if (rich && !rich.isNil()) {
      const attributed = $.NSAttributedString.alloc.initWithRTFDocumentAttributes(rich, null);
      selection = cocoa(attributed.string);
    }
  }
  return {selection: selection || url || "", source_url: url || ""};
}

function promptNote(payload, initial, message) {
  const alert = $.NSAlert.alloc.init;
  alert.messageText = serviceName;
  alert.informativeText = message || payload.selection.slice(0, 240);
  alert.addButtonWithTitle("Создать задачу");
  alert.addButtonWithTitle("Отмена");
  alert.addButtonWithTitle("Во входящие");
  const controls = $.NSView.alloc.initWithFrame($.NSMakeRect(0, 0, 410, 67));
  const field = $.NSTextField.alloc.initWithFrame($.NSMakeRect(0, 42, 410, 24));
  field.placeholderString = "Комментарий или срок, например «вернуться завтра в 10:00»";
  field.toolTip = "Если указана только дата, напомним в 09:00 по Красноярску.";
  field.stringValue = initial;
  const hint = $.NSTextField.labelWithString("Срок без времени — 09:00. Для уведомлений оставьте Спутник работающим в фоне. Вкладку браузера можно закрыть.");
  hint.font = $.NSFont.systemFontOfSize(11);
  hint.textColor = $.NSColor.secondaryLabelColor;
  hint.cell.wraps = true;
  hint.frame = $.NSMakeRect(0, 0, 410, 38);
  controls.addSubview(field);
  controls.addSubview(hint);
  alert.accessoryView = controls;
  alert.window.initialFirstResponder = field;
  $.NSApp.activateIgnoringOtherApps(true);
  const choice = Number(alert.runModal);
  if (choice === Number($.NSAlertSecondButtonReturn)) return null;
  payload.kind = choice === Number($.NSAlertThirdButtonReturn) ? "inbox" : "task";
  return cocoa(field.stringValue);
}

function writeCapture(root, payload) {
  const task = $.NSTask.alloc.init;
  task.launchPath = root + "/.venv/bin/python3";
  task.arguments = ["-E", "-s", "-B", root + "/quick_capture.py"];
  task.currentDirectoryPath = root;
  const input = $.NSPipe.pipe;
  const output = $.NSPipe.pipe;
  task.standardInput = input;
  task.standardOutput = output;
  task.standardError = $.NSFileHandle.fileHandleWithNullDevice;
  task.launch;
  input.fileHandleForWriting.writeData($(JSON.stringify(payload)).dataUsingEncoding($.NSUTF8StringEncoding));
  input.fileHandleForWriting.closeFile;
  const response = output.fileHandleForReading.readDataToEndOfFile;
  task.waitUntilExit;
  return JSON.parse(cocoa($.NSString.alloc.initWithDataEncoding(response, $.NSUTF8StringEncoding)));
}

function capture(board) {
  const payload = selectedContent(board);
  if (!payload.selection.trim() || payload.selection.length > 65536) {
    throw new Error("Выделите от 1 до 65 536 знаков текста.");
  }
  payload.request_id = cocoa($.NSUUID.UUID.UUIDString);
  const root = cocoa($.NSBundle.mainBundle.objectForInfoDictionaryKey("SputnikProjectRoot"));
  let message = "";
  let annotation = "";
  while (true) {
    annotation = promptNote(payload, annotation, message);
    if (annotation === null) return;
    payload.annotation = annotation;
    const result = writeCapture(root, payload);
    if (result.ok) return;
    message = result.error;
  }
}

ObjC.registerSubclass({
  name: "SputnikCaptureProvider",
  methods: {
    "capture:userData:error:": {
      types: ["void", ["id", "id", "id*"]],
      implementation: function (board) {
        try {
          capture(board);
          lastUsed = Date.now();
        } catch (e) {
          const alert = $.NSAlert.alloc.init;
          alert.messageText = serviceName;
          alert.informativeText = e.message && e.message.startsWith("Выделите") ? e.message :
            "Не удалось открыть профиль. Запустите Спутник и повторите сохранение.";
          alert.runModal;
        }
      }
    }
  }
});

let provider;
let lastUsed = Date.now();
function run() {
  provider = $.SputnikCaptureProvider.alloc.init;
  $.NSApplication.sharedApplication.setServicesProvider(provider);
  $.NSRegisterServicesProvider(provider, "SputnikQuickCapture");
  $.NSUpdateDynamicServices();
}
// После операции служба может завершиться. macOS запустит её при следующем выделении.
function idle() {
  if (Date.now() - lastUsed > 90000) Application.currentApplication().quit();
  return 30;
}
