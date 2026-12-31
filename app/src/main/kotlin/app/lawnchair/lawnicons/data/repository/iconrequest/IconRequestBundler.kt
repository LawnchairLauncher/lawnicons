/*
 * Copyright 2025 Lawnchair Launcher
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package app.lawnchair.lawnicons.data.repository.iconrequest

import android.content.Context
import android.graphics.Bitmap
import android.graphics.drawable.AdaptiveIconDrawable
import android.util.Log
import android.util.Xml
import androidx.annotation.VisibleForTesting
import androidx.core.graphics.drawable.toBitmap
import app.lawnchair.lawnicons.data.model.Component
import app.lawnchair.lawnicons.data.model.SystemIconInfo
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.FileWriter
import java.io.Writer
import java.text.Normalizer
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.xmlpull.v1.XmlSerializer

internal object IconRequestBundler {
    suspend fun createIconRequestZip(
        context: Context,
        iconRequestList: List<SystemIconInfo>,
        pointsMap: Map<Component, Int>? = null,
        zipFileName: String = "lawnicons_request.zip",
    ): File? {
        if (iconRequestList.isEmpty()) {
            Log.d(TAG, "Icon request list is empty. No ZIP file created.")
            return null
        }

        val uniqueIconInfoList = createUniqueIconInfoList(iconRequestList)
        val outputDir = context.cacheDir
        val outputFile = File(outputDir, zipFileName)
        var listFile: File? = null
        var appfilterFile: File? = null
        var pointsFile: File? = null

        return withContext(Dispatchers.IO) {
            try {
                // ensure that all metadata files go to the top of the list
                listFile = File.createTempFile("list", ".txt", outputDir)
                appfilterFile = File.createTempFile("appfilter", ".xml", outputDir)

                val activePointsMap = pointsMap?.filterValues { it > 0 }
                if (!activePointsMap.isNullOrEmpty()) {
                    pointsFile = File.createTempFile("points", ".json", outputDir)
                    FileWriter(pointsFile).use { writer ->
                        writer.write(formatPointsJson(activePointsMap))
                    }
                }

                runCatching {
                    FileWriter(listFile).use { writer ->
                        writer.write(formatIconRequestList(iconRequestList))
                    }
                    Log.d(TAG, "Successfully created list file at ${listFile!!.absolutePath}")

                    FileWriter(appfilterFile).use { writer ->
                        uniqueIconInfoList.toAppFilterXML(writer)
                    }
                    Log.d(
                        TAG,
                        "Successfully created appfilter file at ${appfilterFile!!.absolutePath}",
                    )

                    ZipOutputStream(FileOutputStream(outputFile)).use { zos ->
                        uniqueIconInfoList.forEach { uniqueInfo ->
                            val (iconInfo, drawableName) = uniqueInfo
                            val fileName = "$drawableName.png"

                            val entry = ZipEntry(fileName)
                            zos.putNextEntry(entry)

                            val bitmap = if (iconInfo.drawable is AdaptiveIconDrawable) {
                                try {
                                    AdaptiveIconBitmap.toBitmap(iconInfo.drawable)
                                } catch (e: Exception) {
                                    Log.e(
                                        TAG,
                                        "Failed to convert adaptive icon to bitmap for ${iconInfo.label}, using fallback",
                                        e,
                                    )
                                    iconInfo.drawable.toBitmap()
                                }
                            } else {
                                iconInfo.drawable.toBitmap()
                            }

                            val pngByteArray = bitmap.toByteArray()
                            zos.write(pngByteArray)
                            zos.closeEntry()
                            Log.d(TAG, "Added $fileName to ZIP.")
                        }

                        addFileToZip(zos, listFile, "!icon_request_list.txt")
                        addFileToZip(zos, appfilterFile, "!appfilter.xml")
                        pointsFile?.let {
                            addFileToZip(zos, it, "!points.json")
                        }

                        outputFile
                    }
                }.getOrElse { e ->
                    Log.e(TAG, "Error creating ZIP file", e)
                    outputFile.delete()
                    listFile?.delete()
                    appfilterFile?.delete()
                    pointsFile?.delete()
                    null
                }
            } catch (e: Exception) {
                Log.e(TAG, "Error initializing metadata files", e)
                null
            } finally {
                listFile?.delete()
                appfilterFile?.delete()
                pointsFile?.delete()
            }
        }
    }

    @VisibleForTesting
    internal fun formatPointsJson(pointsMap: Map<Component, Int>): String {
        val filteredPoints = pointsMap.filterValues { it > 0 }
        val jsonObject = buildJsonObject {
            filteredPoints.forEach { (component, points) ->
                put(component.flattenToString(), points)
            }
        }
        return jsonObject.toString()
    }

    private fun addFileToZip(zos: ZipOutputStream, file: File, name: String) {
        val entry = ZipEntry(name)
        zos.putNextEntry(entry)
        file.inputStream().use { input ->
            input.copyTo(zos)
        }
        zos.closeEntry()
        Log.d(TAG, "Added ${file.name} to ZIP.")
    }

    /**
     * Sanitizes a string to be suitable for use as a filename.
     *
     * This function performs the following steps:
     * 1. If the input contains "~~", removes everything before the first occurrence,
     *    including the delimiter, and trims the remaining string.
     * 2. Replaces ampersands (including HTML-encoded `&amp;`) with "and".
     * 3. Removes apostrophes and backticks.
     * 4. Normalizes Unicode characters to their decomposed form (NFD).
     * 5. Removes diacritics and non-ASCII characters.
     * 6. Converts the string to lowercase.
     * 7. Replaces consecutive non-alphanumeric characters with a single underscore.
     * 8. Trims leading and trailing underscores.
     * 9. Prefixes an underscore if the resulting name starts with a digit.
     * 10. Returns the default filename `unnamed_icon` if the result is empty.
     *
     * @param label The input string to sanitize.
     * @return The sanitized filename, or `unnamed_icon` if the result is empty.
     */
    @VisibleForTesting
    internal fun normalizeFileName(label: String): String {
        if (label.isEmpty()) {
            return "unnamed_icon"
        }

        // Remove everything before the first "~~", including the delimiter.
        val tildeIndex = label.indexOf("~~")
        val trimmedLabel = if (tildeIndex != -1) {
            label.substring(tildeIndex + 2).trim()
        } else {
            label
        }

        val name = trimmedLabel
            .replace("&amp;", " and ")
            .replace("&", " and ")
            .replace("'", "")
            .replace("\u2019", "")
            .replace("`", "")

        val nfdNormalizedString = Normalizer.normalize(name, Normalizer.Form.NFD)
        val asciiApproximation = Regex("\\p{Mn}+").replace(nfdNormalizedString, "")

        var normalized = asciiApproximation
            .lowercase()
            .replace(Regex("[^a-z0-9]+"), "_")
            .trim('_')

        // Prefix an underscore if the name starts with a digit.
        if (normalized.isNotEmpty() && normalized[0].isDigit()) {
            normalized = "_$normalized"
        }

        return normalized.ifEmpty { "unnamed_icon" }
    }

    private fun Bitmap.toByteArray(): ByteArray {
        val stream = ByteArrayOutputStream()
        compress(Bitmap.CompressFormat.PNG, 100, stream)
        return stream.toByteArray()
    }

    /**
     * Converts a list of SystemIconInfo objects into an XML string representation
     * suitable for an appfilter.
     *
     * @return An XML string representing the appfilter items within a <resources> tag.
     */
    private fun List<UniqueIconInfo>.toAppFilterXML(writer: Writer) {
        val serializer: XmlSerializer = Xml.newSerializer()

        serializer.setOutput(writer)
        serializer.startDocument("UTF-8", true)

        try {
            serializer.setFeature("http://xmlpull.org/v1/doc/features.html#indent-output", true)
        } catch (e: IllegalStateException) {
            // Feature not supported or can't be set at this point
            Log.w(TAG, "XML indentation feature not supported by this serializer.", e)
        }

        serializer.startTag(null, "resources")

        this.forEach { (iconInfo, drawableName) ->
            val componentNameString = iconInfo.component.flattenToString()

            serializer.startTag(null, "item")
            serializer.attribute(null, "component", "ComponentInfo{$componentNameString}")
            serializer.attribute(null, "drawable", drawableName)
            serializer.attribute(null, "name", iconInfo.label)
            serializer.endTag(null, "item")
        }

        serializer.endTag(null, "resources")
        serializer.endDocument()
    }

    @VisibleForTesting
    internal fun createUniqueIconInfoList(iconRequestList: List<SystemIconInfo>): List<UniqueIconInfo> {
        val usedFileNames = mutableMapOf<String, Int>()

        return iconRequestList.map { iconInfo ->
            val baseName = normalizeFileName(iconInfo.label)
            val count = usedFileNames.getOrDefault(baseName, 0)
            val drawableName = if (count > 0) "${baseName}_$count" else baseName
            usedFileNames[baseName] = count + 1
            UniqueIconInfo(iconInfo, drawableName)
        }
    }

    @VisibleForTesting
    internal data class UniqueIconInfo(
        val iconInfo: SystemIconInfo,
        val drawableName: String,
    )
}

fun formatIconRequestList(iconRequestList: List<SystemIconInfo>): String = iconRequestList
    .joinToString(separator = "\n\n") { "${it.label}\n${it.component.flattenToString()}" }

private const val TAG = "IconRequestBundler"
