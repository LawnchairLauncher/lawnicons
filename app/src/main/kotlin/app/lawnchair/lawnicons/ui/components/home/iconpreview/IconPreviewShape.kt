/*
 * Copyright 2024 The Android Open Source Project
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package app.lawnchair.lawnicons.ui.components.home.iconpreview

import androidx.compose.foundation.shape.CornerRounding
import androidx.compose.foundation.shape.PolygonShape
import androidx.compose.foundation.shape.PolygonShapeGeometry
import androidx.compose.foundation.shape.PolygonShapeScope
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Outline
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.LayoutDirection
import kotlin.math.PI
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin

fun PolygonShape.Companion.fourSidedCookie() = PolygonShape {
    customPolygon(
        points = listOf(
            PointNRound(Offset(1.237f, 1.236f), CornerRounding.fraction(0.258f)),
            PointNRound(Offset(0.500f, 0.918f), CornerRounding.fraction(0.233f)),
        ),
        reps = 4,
    )
}.applyScale(1.1f)

fun PolygonShape.Companion.gem() = PolygonShape {
    customPolygon(
        points = listOf(
            PointNRound(Offset(0.499f, 1.023f), CornerRounding.fraction(0.241f, 0.778f)),
            PointNRound(Offset(-0.005f, 0.792f), CornerRounding.fraction(0.208f)),
            PointNRound(Offset(0.073f, 0.258f), CornerRounding.fraction(0.228f)),
            PointNRound(Offset(0.433f, -0.000f), CornerRounding.fraction(0.491f)),
        ),
        reps = 1,
        mirroring = true,
    )
}.applyScale(0.97f)

fun PolygonShape.Companion.verySunny() = PolygonShape {
    customPolygon(
        points = listOf(
            PointNRound(Offset(0.500f, 1.080f), CornerRounding.fraction(0.085f)),
            PointNRound(Offset(0.358f, 0.843f), CornerRounding.fraction(0.085f)),
        ),
        reps = 8,
    )
}.applyScale(1.02f)

fun Shape.skipEmptySize(): Shape = object : Shape {
    override fun createOutline(
        size: Size,
        layoutDirection: LayoutDirection,
        density: Density,
    ): Outline {
        if (size.width <= 0f || size.height <= 0f) {
            return Outline.Rectangle(Rect.Zero)
        }
        return this@skipEmptySize.createOutline(size, layoutDirection, density)
    }
}

private fun PolygonShape.applyScale(scaleFactor: Float = 1.05f) = this.apply {
    transform {
        scaleToFit(contentScale = ContentScale.Fit)
        scale(scaleFactor, scaleFactor)
    }
}

private fun PolygonShapeScope.customPolygon(
    points: List<PointNRound>,
    reps: Int,
    center: Offset = Offset(0.5f, 0.5f),
    mirroring: Boolean = false,
): PolygonShapeGeometry {
    val actualPoints = doRepeat(points, reps, center, mirroring)
    return polygon(
        vertices = actualPoints.map { it.offset },
        perVertexRounding = actualPoints.map { it.rounding },
        center = center,
    )
}

private data class PointNRound(
    val offset: Offset,
    val rounding: CornerRounding = CornerRounding.Unrounded,
)

private fun Offset.rotateDegrees(angle: Float, center: Offset = Offset.Zero): Offset {
    val a = angle.toRadians()
    val off = this - center
    return Offset(off.x * cos(a) - off.y * sin(a), off.x * sin(a) + off.y * cos(a)) + center
}

private fun Offset.angleDegrees(): Float = atan2(y, x) * 180f / PI.toFloat()

private fun Float.toRadians(): Float = this / 360f * 2 * PI.toFloat()

private fun doRepeat(
    points: List<PointNRound>,
    reps: Int,
    center: Offset,
    mirroring: Boolean,
): List<PointNRound> = if (mirroring) {
    buildList {
        val angles = points.map { (it.offset - center).angleDegrees() }
        val distances = points.map { (it.offset - center).getDistance() }
        val actualReps = reps * 2
        val sectionAngle = 360f / actualReps
        repeat(actualReps) { rep ->
            points.indices.forEach { index ->
                val i = if (rep % 2 == 0) index else points.lastIndex - index
                if (i > 0 || rep % 2 == 0) {
                    val a = (
                        sectionAngle * rep +
                            if (rep % 2 == 0) {
                                angles[i]
                            } else {
                                sectionAngle - angles[i] + 2 * angles[0]
                            }
                        ).toRadians()
                    val finalPoint = Offset(cos(a), sin(a)) * distances[i] + center
                    add(PointNRound(finalPoint, points[i].rounding))
                }
            }
        }
    }
} else {
    points.size.let { np ->
        (0 until np * reps).map {
            val point = points[it % np].offset.rotateDegrees((it / np) * 360f / reps, center)
            PointNRound(point, points[it % np].rounding)
        }
    }
}
