import { detectFeatures } from './features.js';

// Builds the WGSL for one path-tracing kernel. A block wrapped in ifFeature() is only emitted when some material in
// the scene uses that feature, so the shader compiler never sees code no material can reach.
export function buildKernel( materials ) {

	const features = detectFeatures( materials );
	const ifFeature = ( name, code ) => features.has( name ) ? code : '';

	return /* wgsl */`
fn bsdfEval( surf: SurfaceRecord, wo: vec3f, wi: vec3f ) -> vec3f {

	var color = diffuseEval( surf, wo, wi ) + specularEval( surf, wo, wi );
	${ ifFeature( 'SHEEN', /* wgsl */`
	color = sheenEval( surf, wo, wi ) + color * sheenAlbedoScale( surf, wo );
	` ) }
	${ ifFeature( 'FILM', /* wgsl */`
	if ( surf.filmThickness > 0.0 ) {

		let film = filmFresnel( surf, wo, wi );
		color = mix( color, color * film, surf.filmWeight );

	}
	` ) }

	return color;

}

fn transmissionFresnel( surf: SurfaceRecord, wo: vec3f ) -> vec3f {

	var f = schlickFresnel( surf.f0, dot( wo, surf.normal ) );
	${ ifFeature( 'FILM', /* wgsl */`
	if ( surf.filmThickness > 0.0 ) {

		f = mix( f, filmFresnel( surf, wo, surf.normal ), surf.filmWeight );

	}
	` ) }

	return f;

}
`;

}
