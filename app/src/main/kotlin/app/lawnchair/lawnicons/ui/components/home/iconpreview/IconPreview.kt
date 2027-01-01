/*
 * Copyright 2024 Lawnchair Launcher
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

package app.lawnchair.lawnicons.ui.components.home.iconpreview

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.CornerRounding
import androidx.compose.foundation.shape.MorphPolygonShape
import androidx.compose.foundation.shape.PolygonShape
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.dp
import app.lawnchair.lawnicons.data.model.IconInfo
import app.lawnchair.lawnicons.ui.LocalLawniconsActions
import app.lawnchair.lawnicons.ui.util.PreviewLawnicons
import app.lawnchair.lawnicons.ui.util.PreviewProviders
import app.lawnchair.lawnicons.ui.util.SampleData

/**
 * Background for icon tiles in the grid.
 *
 * Previously used a low-alpha primary elevation overlay on [surface], which
 * often matched [onPrimaryContainer] icon tints under dark dynamic color and
 * made glyphs hard to see (see #3867). Prefer an explicit container step so
 * both light and dark themes keep clear shape/glyph separation.
 */
val ColorScheme.iconColor: Color
    get() = surfaceContainerHigh

@Composable
fun IconPreview(
    iconInfo: IconInfo,
    modifier: Modifier = Modifier,
    iconBackground: Color? = null,
    showSheet: Boolean = false,
    onToggleSheet: (Boolean) -> Unit = {},
) {
    val actions = LocalLawniconsActions.current
    IconPreview(
        iconInfo = iconInfo,
        onSendResult = actions.onSendResult,
        modifier = modifier,
        iconBackground = iconBackground,
        isIconPicker = actions.isIconPicker,
        showSheet = showSheet,
        onToggleSheet = onToggleSheet,
    )
}

@Composable
fun IconPreview(
    iconInfo: IconInfo,
    onSendResult: (IconInfo) -> Unit,
    modifier: Modifier = Modifier,
    iconBackground: Color? = null,
    isIconPicker: Boolean = false,
    showSheet: Boolean = false,
    onToggleSheet: (Boolean) -> Unit = {},
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isPressed by interactionSource.collectIsPressedAsState()
    val progress by animateFloatAsState(if (showSheet || isPressed) 1f else 0f)
    val shape = remember {
        MorphPolygonShape(
            start = when (iconInfo.componentNames.map { it.label }.distinct().size) {
                1 -> PolygonShape.circle()
                2 -> PolygonShape.fourSidedCookie()
                3 -> PolygonShape.gem()
                else -> PolygonShape.verySunny()
            },
            end = PolygonShape.rectangle(CornerRounding.dp(16.dp)),
            progress = { progress },
        ).skipEmptySize()
    }

    Box(
        contentAlignment = Alignment.Center,
        modifier = modifier
            .padding(all = 8.dp)
            .aspectRatio(ratio = 1F)
            .clip(shape = shape)
            .clickable(
                onClick = {
                    if (isIconPicker) {
                        onSendResult(iconInfo)
                    } else {
                        onToggleSheet(true)
                    }
                },
                interactionSource = interactionSource,
            )
            .background(
                color = iconBackground ?: if (showSheet) {
                    MaterialTheme.colorScheme.surfaceVariant
                } else {
                    MaterialTheme.colorScheme.iconColor
                },
            ),
    ) {
        if (LocalInspectionMode.current) {
            Icon(
                iconInfo.fallbackImage,
                contentDescription = null,
                modifier = Modifier.fillMaxSize(0.6f),
                tint = if (showSheet) {
                    MaterialTheme.colorScheme.onSurfaceVariant
                } else {
                    MaterialTheme.colorScheme.onSurface
                },
            )
        } else {
            Icon(
                painter = painterResource(iconInfo.drawableId),
                contentDescription = null,
                modifier = Modifier.fillMaxSize(0.6f),
                tint = if (showSheet) {
                    MaterialTheme.colorScheme.onSurfaceVariant
                } else {
                    MaterialTheme.colorScheme.onSurface
                },
            )
        }
    }
    AnimatedVisibility(showSheet) {
        IconInfoSheet(
            iconInfo = iconInfo,
        ) {
            onToggleSheet(it)
        }
    }
}

@PreviewLawnicons
@Composable
private fun IconPreviewComposablePreview() {
    PreviewProviders {
        IconPreview(
            iconInfo = SampleData.iconInfoSample,
            {},
        )
    }
}
