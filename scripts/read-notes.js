ObjC.import('Foundation')
ObjC.import('AppKit')

const fileManager = $.NSFileManager.defaultManager
const imageName = /\.(avif|gif|heic|heif|jpe?g|png|tiff?|webp)$/i

function execute(command, args) {
  const task = $.NSTask.alloc.init
  task.executableURL = $.NSURL.fileURLWithPath(command)
  task.arguments = $(args)
  if (!task.launchAndReturnError(null)) throw new Error(`Could not launch ${command}`)
  task.waitUntilExit
  if (task.terminationStatus !== 0) throw new Error(`${command} exited with status ${task.terminationStatus}`)
}

function snapshot(destination) {
  if ($.NSRunningApplication.runningApplicationsWithBundleIdentifier('com.apple.Notes').count === 0) {
    execute('/usr/bin/open', ['-g', '-j', '-b', 'com.apple.Notes'])
  }
  const app = Application('com.apple.Notes')
  const accounts = app.accounts.whose({name: 'iCloud'})()
  if (accounts.length !== 1) throw new Error('Expected one iCloud Notes account')

  const roots = accounts[0].folders.whose({name: 'Recipes'})()
  if (roots.length !== 1) throw new Error('Expected one Recipes folder in iCloud Notes')

  const notes = new Map()
  let images = 0

  function walk(callback) {
    const seen = new Set()
    function visit(folder, path) {
      const id = folder.id()
      if (seen.has(id)) return
      seen.add(id)
      for (const childID of folder.folders.id()) {
        const child = folder.folders.byId(childID)
        visit(child, [...path, child.name()])
      }
      callback(folder, path)
    }
    visit(roots[0], [])
  }

  function readNote(note, identifier, path) {
    const record = {id: identifier, title: note.name(), folder: path, locked: note.passwordProtected()}
    if (record.locked) return record

    record.html = note.body()
    record.attachments = note.attachments().map(attachment => {
      const name = attachment.name() || ''
      const cid = attachment.contentIdentifier() || ''
      const url = attachment.url() || ''
      const photo = imageName.test(name) || (
        !/\.[a-z\d]+$/i.test(name) && !url && cid && record.html.includes(cid)
      )
      const item = {id: attachment.id(), name, cid, url, photo}
      if (photo) {
        const file = `image-${++images}`
        try {
          app.save(attachment, {in: Path(`${destination}/${file}`)})
          item.file = file
        } catch (error) {
          item.error = String(error.message || error)
        }
      }
      return item
    })
    return record
  }

  walk((folder, path) => {
    for (const identifier of folder.notes.id()) {
      if (notes.has(identifier)) continue
      try {
        notes.set(identifier, readNote(folder.notes.byId(identifier), identifier, path))
      } catch (error) {
        if (folder.notes.id().includes(identifier)) {
          throw new Error(`Could not read a note after ${notes.size} successful reads: ${error.message || error}`)
        }
      }
    }
  })

  // Use current membership if a note moved while its contents were being collected.
  const current = new Map()
  walk((folder, path) => {
    for (const identifier of folder.notes.id()) {
      if (current.has(identifier)) continue
      if (!notes.has(identifier)) throw new Error('Recipes changed during export; the next run will retry')
      current.set(identifier, {...notes.get(identifier), folder: path})
    }
  })
  const data = $(JSON.stringify({notes: [...current.values()]})).dataUsingEncoding($.NSUTF8StringEncoding)
  if (!data.writeToFileAtomically(`${destination}/snapshot.json`, true)) {
    throw new Error('Could not write the Notes snapshot')
  }
}

function run(argv) {
  if (argv.length === 1) {
    snapshot(argv[0])
    return
  }
  if (argv.length !== 3) throw new Error('Supply a snapshot folder or the Python executable, sync script, and state folder')

  const [python, syncScript, state] = argv
  const destination = `${state}/scan-${ObjC.unwrap($.NSUUID.UUID.UUIDString)}`
  if (!fileManager.createDirectoryAtPathWithIntermediateDirectoriesAttributesError(destination, false, $({NSFilePosixPermissions: 0o700}), null)) {
    throw new Error('Could not create a private Notes snapshot directory')
  }

  try {
    snapshot(destination)
    execute(python, [syncScript, 'publish', destination, state])
  } finally {
    fileManager.removeItemAtPathError(destination, null)
  }
}
