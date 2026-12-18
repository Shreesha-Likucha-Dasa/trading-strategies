package com.straddlelab.v31.data

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.Settings
import androidx.core.content.ContextCompat
import java.io.File
import java.io.FileOutputStream

data class ResolvedDb(
    val path: String,
    val sourceLabel: String, // "SDCard" | "Imported" | "APK Bundled"
    val lastModified: Long,
)

object StorageHelper {
    private const val PREFS_NAME = "straddle_lab_prefs"
    private const val KEY_DB_PATH = "custom_db_path"
    private const val KEY_BUNDLED_ASSET_SIZE = "bundled_asset_size"
    private const val KEY_DOWNLOAD_ON_REFRESH = "download_on_refresh"
    const val DEFAULT_SUBDIR = "StraddleLab"
    const val DEFAULT_FILENAME = "mobile_straddle.sqlite"
    const val BUNDLED_FILENAME = "bundled_mobile_straddle.sqlite"

    fun isDownloadOnRefreshEnabled(context: Context): Boolean =
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_DOWNLOAD_ON_REFRESH, true)

    fun setDownloadOnRefreshEnabled(context: Context, enabled: Boolean) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_DOWNLOAD_ON_REFRESH, enabled)
            .apply()
    }

    fun candidateSdcardPaths(context: Context): List<String> {
        val sdRoot = Environment.getExternalStorageDirectory().absolutePath
        val saved = getSavedDbPath(context)
        val appImported = File(context.filesDir, DEFAULT_FILENAME).absolutePath
        val appBundled = File(context.filesDir, BUNDLED_FILENAME).absolutePath
        return listOfNotNull(
            saved?.takeIf { it.isNotBlank() && it != appImported && it != appBundled },
            "$sdRoot/$DEFAULT_SUBDIR/$DEFAULT_FILENAME",
            "$sdRoot/Download/$DEFAULT_SUBDIR/$DEFAULT_FILENAME",
            "$sdRoot/Download/$DEFAULT_FILENAME",
            "$sdRoot/Documents/$DEFAULT_SUBDIR/$DEFAULT_FILENAME",
        ).distinct()
    }

    fun defaultSuggestedSdcardPath(): String =
        "${Environment.getExternalStorageDirectory().absolutePath}/$DEFAULT_SUBDIR/$DEFAULT_FILENAME"

    fun getSavedDbPath(context: Context): String? =
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE).getString(KEY_DB_PATH, null)

    fun saveDbPath(context: Context, path: String) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_DB_PATH, path.trim())
            .apply()
    }

    fun hasAllFilesAccess(context: Context): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Environment.isExternalStorageManager()
        } else {
            ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.READ_EXTERNAL_STORAGE,
            ) == PackageManager.PERMISSION_GRANTED
        }
    }

    fun buildManageAllFilesIntent(context: Context): Intent {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            try {
                Intent(
                    Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                    Uri.parse("package:${context.packageName}"),
                )
            } catch (_: Exception) {
                Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION)
            }
        } else {
            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
                data = Uri.parse("package:${context.packageName}")
            }
        }
    }

    fun ensureBundledDbExtracted(context: Context): File? {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val dest = File(context.filesDir, BUNDLED_FILENAME)
        val assetLen = try {
            context.assets.openFd(DEFAULT_FILENAME).use { it.length }
        } catch (_: Exception) {
            -1L
        }
        val assetStreamOpen = try {
            context.assets.open(DEFAULT_FILENAME)
        } catch (_: Exception) {
            return if (dest.isFile && dest.length() > 4096) dest else null
        }

        val savedSize = prefs.getLong(KEY_BUNDLED_ASSET_SIZE, -1L)
        val alreadyValid = dest.isFile && dest.length() > 4096 &&
            (assetLen <= 0L || (dest.length() == assetLen && savedSize == assetLen))
        if (alreadyValid) {
            assetStreamOpen.close()
            return dest
        }

        val tmp = File(context.filesDir, "$BUNDLED_FILENAME.tmp")
        assetStreamOpen.use { input ->
            FileOutputStream(tmp).use { output ->
                val buf = ByteArray(512 * 1024)
                while (true) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    output.write(buf, 0, n)
                }
                output.flush()
            }
        }
        if (dest.exists()) dest.delete()
        if (!tmp.renameTo(dest)) {
            tmp.copyTo(dest, overwrite = true)
            tmp.delete()
        }
        prefs.edit().putLong(KEY_BUNDLED_ASSET_SIZE, dest.length()).apply()
        return dest
    }

    fun resolveBestDb(context: Context): ResolvedDb? {
        var sdCandidate: ResolvedDb? = null
        for (p in candidateSdcardPaths(context)) {
            val f = File(p)
            if (f.isFile && f.canRead() && f.length() > 4096) {
                sdCandidate = ResolvedDb(f.absolutePath, "SDCard", f.lastModified())
                break
            }
        }
        val imported = File(context.filesDir, DEFAULT_FILENAME)
        val localCandidate = if (imported.isFile && imported.canRead() && imported.length() > 4096) {
            ResolvedDb(imported.absolutePath, "Local DB", imported.lastModified())
        } else {
            null
        }

        // Prefer whichever of SDCard or Local DB is newer so manual adb pushes win immediately,
        // while in-app downloaded updates in filesDir aren't clobbered by an older /sdcard copy.
        if (sdCandidate != null && localCandidate != null) {
            return if (sdCandidate.lastModified >= localCandidate.lastModified) sdCandidate else localCandidate
        }
        if (sdCandidate != null) return sdCandidate
        if (localCandidate != null) return localCandidate

        // 3. Fallback to initial DB bundled inside the APK
        val bundled = ensureBundledDbExtracted(context)
        if (bundled != null && bundled.isFile && bundled.canRead() && bundled.length() > 4096) {
            return ResolvedDb(bundled.absolutePath, "APK Bundled", bundled.lastModified())
        }
        return null
    }

    private fun copyFileAtomic(src: File, dest: File) {
        dest.parentFile?.mkdirs()
        val tmp = File(dest.parentFile, "${dest.name}.tmp")
        src.inputStream().use { input ->
            FileOutputStream(tmp).use { output ->
                val buf = ByteArray(512 * 1024)
                while (true) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    output.write(buf, 0, n)
                }
                output.flush()
            }
        }
        if (dest.exists()) dest.delete()
        if (!tmp.renameTo(dest)) {
            tmp.copyTo(dest, overwrite = true)
            tmp.delete()
        }
    }

    /**
     * Return a writable (dbPath, sourceLabel) target.
     * - Writable /sdcard DBs are updated in place.
     * - APK Bundled DBs are copied into filesDir/mobile_straddle.sqlite first so asset checks never revert updates.
     * - If no DB exists yet, creates one in /sdcard (if All Files Access granted) or filesDir.
     */
    fun prepareWritableDbPath(context: Context, activeResolved: ResolvedDb?): Pair<String, String> {
        if (activeResolved == null) {
            if (hasAllFilesAccess(context)) {
                val sdFile = File(defaultSuggestedSdcardPath())
                sdFile.parentFile?.mkdirs()
                if (sdFile.parentFile?.canWrite() == true) {
                    return sdFile.absolutePath to "SDCard"
                }
            }
            val localFile = File(context.filesDir, DEFAULT_FILENAME)
            return localFile.absolutePath to "Local DB"
        }

        if (activeResolved.sourceLabel == "SDCard") {
            val f = File(activeResolved.path)
            if (f.canWrite() && f.parentFile?.canWrite() == true) {
                return f.absolutePath to "SDCard"
            }
            val dest = File(context.filesDir, DEFAULT_FILENAME)
            copyFileAtomic(f, dest)
            return dest.absolutePath to "Local DB"
        }

        if (activeResolved.sourceLabel == "APK Bundled") {
            val dest = File(context.filesDir, DEFAULT_FILENAME)
            if (!dest.isFile || dest.length() <= 4096) {
                copyFileAtomic(File(activeResolved.path), dest)
            }
            return dest.absolutePath to "Local DB"
        }

        return activeResolved.path to "Local DB"
    }

    fun copyPickedUriToAppStorage(context: Context, uri: Uri): String {
        val dest = File(context.filesDir, DEFAULT_FILENAME)
        val tmp = File(context.filesDir, "$DEFAULT_FILENAME.tmp")
        context.contentResolver.openInputStream(uri)?.use { input ->
            FileOutputStream(tmp).use { output ->
                val buf = ByteArray(512 * 1024)
                while (true) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    output.write(buf, 0, n)
                }
                output.flush()
            }
        } ?: throw IllegalStateException("Could not open selected file.")
        if (dest.exists()) dest.delete()
        if (!tmp.renameTo(dest)) {
            tmp.copyTo(dest, overwrite = true)
            tmp.delete()
        }
        saveDbPath(context, dest.absolutePath)
        return dest.absolutePath
    }
}
