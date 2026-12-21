// Work around a Windows symlink quirk observed on this machine:
// CreateSymbolicLinkW may create the link yet Node reports EBADF, and when the
// link's parent directory does not exist Windows also reports EBADF instead of
// ENOENT. pnpm treats EBADF as fatal. We only swallow EBADF after verifying the
// link really exists and points at the requested target; otherwise we create
// the parent directory once and retry, still verifying the result.
'use strict';

if (process.platform === 'win32') {
  const fs = require('node:fs');
  const path = require('node:path');

  function resolveTarget(linkPath, target) {
    return path.resolve(path.dirname(linkPath), target).toLowerCase();
  }

  function linkMatches(linkPath, target) {
    try {
      const st = fs.lstatSync(linkPath);
      if (!st.isSymbolicLink()) return false;
      const raw = fs.readlinkSync(linkPath);
      const rawAbs = path.isAbsolute(raw)
        ? raw
        : path.resolve(path.dirname(linkPath), raw);
      return path.resolve(rawAbs).toLowerCase() === resolveTarget(linkPath, target);
    } catch {
      return false;
    }
  }

  const origSync = fs.symlinkSync;
  fs.symlinkSync = function (target, linkPath, type) {
    try {
      return origSync.call(fs, target, linkPath, type);
    } catch (err) {
      if (!err || err.code !== 'EBADF') throw err;
      if (linkMatches(linkPath, target)) return undefined;
      try {
        fs.mkdirSync(path.dirname(linkPath), { recursive: true });
      } catch {
        // Fall through to the retry; the original error is reported if it fails.
      }
      try {
        return origSync.call(fs, target, linkPath, type);
      } catch (err2) {
        if (err2 && err2.code === 'EBADF' && linkMatches(linkPath, target)) return undefined;
        throw err2;
      }
    }
  };

  const origCb = fs.symlink;
  fs.symlink = function (target, linkPath, type, callback) {
    if (typeof type === 'function') {
      callback = type;
      type = undefined;
    }
    return origCb.call(fs, target, linkPath, type, (err) => {
      if (!err || err.code !== 'EBADF') return callback(err);
      if (linkMatches(linkPath, target)) return callback(null);
      fs.mkdir(path.dirname(linkPath), { recursive: true }, () => {
        origCb.call(fs, target, linkPath, type, (err2) => {
          if (err2 && err2.code === 'EBADF' && linkMatches(linkPath, target)) return callback(null);
          callback(err2);
        });
      });
    });
  };

  const origPromise = fs.promises.symlink;
  fs.promises.symlink = async function (target, linkPath, type) {
    try {
      return await origPromise.call(fs.promises, target, linkPath, type);
    } catch (err) {
      if (!err || err.code !== 'EBADF') throw err;
      if (linkMatches(linkPath, target)) return undefined;
      try {
        await fs.promises.mkdir(path.dirname(linkPath), { recursive: true });
      } catch {
        // Fall through to the retry; the original error is reported if it fails.
      }
      try {
        return await origPromise.call(fs.promises, target, linkPath, type);
      } catch (err2) {
        if (err2 && err2.code === 'EBADF' && linkMatches(linkPath, target)) return undefined;
        throw err2;
      }
    }
  };
}